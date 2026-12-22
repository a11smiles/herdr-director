"""Exercise Director pulls and dispatch against a paged board and a signed journal."""
from functools import partial
import json
import hashlib
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from recovery_fixture import recovery_sources
from unittest.mock import patch

from kit.runtime.authority import Authority,canonical
from kit.runtime.analyst import task_review,require_task_review
from kit.runtime.admission import release_claims
from kit.runtime.broker import Broker,admitted_stage
from kit.runtime.director_channel import DirectorChannel,mailbox,mount_mailbox
from kit.runtime.dispatch import acknowledge,new_state
from kit.runtime.journal import Journal,SignedJournal
from kit.runtime.scope_intake import register_selected
from kit.runtime.tracker import selection_queue
from kit.runtime.plans import save_plan
from kit.runtime.monitor import DeliveryWatch
from kit.runtime.worker_receipts import action_area
from kit.runtime.workflow import begin_task
from test_director_split import director_command


class RequirementRefillTests(unittest.TestCase):
    def test_newly_unblocked_sibling_wins_the_next_free_slot_and_existing_receipts_survive(self):
        self.exercise()

    def test_waiting_and_blocked_trigger_one_replacement_at_caps_three_and_four_and_resume_rechecks_capacity(self):
        for cap,signal,expected in ((3,"WAITING",10),(4,"BLOCKED",20)):
            with self.subTest(cap=cap):
                self.exercise(cap,signal,expected)

    def test_current_parent_coverage_holds_only_affected_work_and_changed_task_cannot_start_under_an_old_scope(self):
        self.exercise(coverage=True)

    def test_a_later_free_slot_admits_the_other_leaf_once_while_the_root_still_waits(self):
        self.exercise(3,"WAITING",10,extra_leaf=True)

    def exercise(self,cap=7,signal=None,expected=None,coverage=False,extra_leaf=False):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            slug="fixture/queue"
            key=root/"key"
            subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",key],check=True)
            trust=root/"trust"
            trust.write_text("process-owner,process-journal,process-scope "+key.with_suffix(".pub").read_text())
            authority=Authority(trust)
            remote=root/"journal.git"
            subprocess.run(["git","init","--bare","-q",remote],check=True)
            store=SignedJournal(Journal(root/"cache",str(remote)),slug,authority,key)
            owner=dict(machine="m",terminal="t1")
            receipt="d"*64
            state=new_state(slug)
            state.update(owner=owner,epoch=1,directorLaunch=dict(owner,id=receipt,state="launched"),
                         scopeIntake=dict(issue=1,since="2025-01-01T00:00:00+00:00"))
            begin_task(state,80,["Existing work"])
            begin_task(state,81,["Existing work"])
            if not signal:
                state["tasks"]["81"]["launchAdmission"]=dict(hotFiles=[],writeFiles=["shared/existing.py"])
                # Task 81 WRITES that file now (its development turn is out): only a writer holds files against a sibling.
                state["actions"]["dev81"]=dict(id="dev81",issue=81,stage="development",status="acknowledged",epoch=1,terminal="t81")
                state["tasks"]["81"]["active"]="dev81"
            if signal:
                plan,_=save_plan(root/"head.plans","## Criterion 1\nExisting work\nCheck output.\n## Scope\n- `content`\n",["Existing work"])
                state["tasks"]["80"].update(approvedPlan=plan,stage="development",scope_evidence="original",
                                            historyBaseline=dict(remaining=dict(development=5)))
                original=admitted_stage(state,80,"development","existing",1)
                acknowledge(state,original["id"],1,"t80")
            store.append(None,state)
            cfg=dict(project=slug,machine="m",worktree=tmp,witness=tmp+"/head",checkoutRoot=tmp,workerImage="fixture",
                     directorSigningKey=str(key),dispatchEnabled=True,automaticSources=True,
                     targets=dict(refinement=dict(role="architect"),development=dict(role="developer")))
            observed={"t1","t80","t81","t82"}
            launches=[]
            def send(action):
                launches.append(action["issue"])
                return "t"+str(action["issue"])
            if cap==3:
                observed.remove("t82")
            broker=Broker(slug,store,authority,{"refinement":send,"development":send},machine="m",capacity=lambda:(cap,observed))
            channel=DirectorChannel(cfg,store,broker,authority,team_transport=send)
            self.addCleanup(channel.close)
            mount_mailbox(cfg,receipt,["docker","run","fixture"])
            run=partial(director_command,channel,mailbox(cfg,receipt))
            tracker=dict(kind="github-project",number=2,owner="fixture",statusField="Status",openStatuses=["In Progress"],doneStatus="Done")
            project=dict(tracker=tracker,train=dict(mergedStatus="Merged"))
            (root/".process").mkdir()
            (root/".process/project.json").write_text(json.dumps(project))
            binding=dict(root=tmp,slug=slug,project=project)
            parents={80:50,81:41,10:41,11:41,12:41,13:41,20:50,30:40}
            runnable={10,20,30}
            if signal:
                runnable.add(13)
            def inventory(args):
                if args[0]=="project":
                    return {"id":"P"}
                rows=[]
                for n,parent in parents.items():
                    task=dict(__typename="Issue",number=n,state="OPEN",createdAt="2026-12-01",issueType=dict(name="Task"),
                              repository=dict(nameWithOwner=slug),parent=dict(number=parent,repository=dict(nameWithOwner=slug)))
                    rows.append(dict(id=str(n),content=task,isArchived=False,iteration=None,
                                     status=dict(name="In Progress" if n in {80,81} else "Planned")))
                offset=4 if "cursor=next" in args else 0
                return dict(data=dict(node=dict(iterationField=None,items=dict(totalCount=len(rows),nodes=rows[offset:offset+4],
                    pageInfo=dict(hasNextPage=not offset,endCursor=None if offset else "next")))))
            def scope(binding,row):
                paths={10:"shared/first.py",11:"shared/existing.py",12:"shared/first.py",13:"shared/parallel.py"}
                name=paths.get(row["issue"])
                body="### Write scope\n- `"+name+"`" if name else ""
                return dict(body=body,createdAt="2026-12-01T00:00:00Z",closedByPullRequestsReferences=dict(totalCount=0)),["Deliver "+str(row["issue"])]
            if coverage:
                tracker["requirementCoverage"]=True
                review_failure={}
                def assessment(cfg,store,binding,parent,enabled,capacity):
                    if parent==41:
                        return dict(requirement=41,ready=False,next="correct-requirement",
                                    gaps=[dict(issue=41,reason="missing verification coverage")])
                    if "unreadable" in review_failure:
                        raise OSError("unavailable archive")
                    texts={str(n):hashlib.sha256(canonical([current.get(n,"Deliver "+str(n))])).hexdigest()
                           for n,p in parents.items() if p==parent}
                    if "gap" in review_failure:
                        # The real assessment returns each Task's criteria digest with every verdict, ready or not.
                        return dict(requirement=parent,ready=False,next="correct-requirement",gaps=[review_failure["gap"]],
                                    taskCriteria=texts)
                    return dict(requirement=parent,ready=True,next="ready",taskCriteria=texts)
                current={}
                native=lambda root,issue:dict(ready=issue in runnable,size=dict(requirement=parents[issue]),gaps=[])
                observed_review=partial(task_review,ready=native,review=assessment)
                broker.check_iteration=lambda issue:require_task_review(cfg,store,binding,issue,channel.enabled,broker.capacity,
                                                                        ready=native,review=assessment)
            def recovered_terminal(key):
                row=store.read()[1]["actions"][key]
                address="t"+str(row["issue"])
                return address if address in observed or row["issue"] in launches else None
            with recovery_sources(slug,recovered_terminal),patch("kit.runtime.director_channel.find_director",return_value="t1"), \
                    patch("kit.runtime.director_channel.project_binding",return_value=binding), \
                    patch("kit.runtime.director_channel.selection_queue",partial(selection_queue,read=inventory)), \
                    patch("kit.runtime.director_channel.register_selected",partial(register_selected,observe=scope,ready=lambda _,n:n in runnable)):
                def launch(expected):
                    choice=run("next")
                    self.assertEqual((choice["next"],choice["issue"]),("dispatch",expected))
                    action=run("dispatch",str(expected))
                    self.assertEqual(run("dispatch",str(expected))["id"],action["id"])
                if coverage:
                    with patch("kit.runtime.analyst.task_review",side_effect=observed_review):
                        choice=run("next")
                    self.assertEqual(choice["issue"],20)
                    review_failure["gap"]=dict(issue=20,reason="split independent outcomes",
                                               outcomes=["Deliver the existing result","Export a separate report"])
                    with self.assertRaisesRegex(AssertionError,"Deliver the existing result / Export a separate report"):
                        run("dispatch","20")
                    self.assertEqual(launches,[])
                    for issue,reason in ((57,"applicable Question needs a recorded owner answer"),
                                         (50,"missing verification coverage")):
                        review_failure["gap"]=dict(issue=issue,reason=reason)
                        with self.assertRaisesRegex(AssertionError,"#"+str(issue)):
                            run("dispatch","20")
                        self.assertEqual(launches,[])
                    # The size of an existing Requirement is the analyst's to tidy: it holds the Requirement from
                    # being complete and never a Task that delivers its own criteria.
                    review_failure["gap"]=dict(issue=50,reason="Requirement sizing failed (11 Tasks)")
                    sized=observed_review(cfg,store,binding,20,channel.enabled,broker.capacity)
                    self.assertEqual((sized["ready"],sized["gaps"]),(True,[]))
                    self.assertEqual(launches,[])
                    review_failure.clear()
                    review_failure["unreadable"]=True
                    with self.assertRaisesRegex(AssertionError,"restore-readiness-evidence"):
                        run("dispatch","20")
                    review_failure.clear()
                    current[20]="Add an independent exporter."
                    with self.assertRaisesRegex(AssertionError,"record-scope-decision"):
                        run("dispatch","20")
                    self.assertEqual(launches,[])
                    self.assertNotIn("20/refinement",store.read()[1]["stages"])
                    del current[20]
                    self.assertEqual(run("dispatch","20")["issue"],20)
                    self.assertEqual(launches,[20])
                    return
                if signal:
                    parents.update({80:41,81:50})
                    from kit.runtime.blockers import dependency_graph
                    peers={80:[11,12],11:[10],12:[13],10:[],13:[]}
                    def graph(binding,n):
                        def native_edge(b,i):
                            return dict(issue=i,repository=b["slug"],relationships=[
                                dict(repository=b["slug"],number=p,state="open",type="Task",rule="same-parent-peer")
                                for p in peers[i]])
                        return dependency_graph(binding,n,observe=native_edge)
                    if signal=="BLOCKED":
                        runnable.difference_update({10,13})
                    area=action_area(cfg,original["id"])
                    (area/"grant").mkdir(parents=True)
                    (area/"grant/base").write_text("a"*40)
                    (area/"checkout/.plans/director").mkdir(parents=True)
                    (area/"checkout/content").write_bytes(b"preserved")
                    (area/"initial-status.json").write_text("null")
                    (area/"checkout/.plans/director/status.md").write_text(signal+": fixture")
                    info=dict(address="t80",state="live")
                    from kit.runtime.refill import refresh_dependencies,dependency_delivery
                    tick=[int(time.time())]
                    notifications=[]
                    def deliver(args,**kwargs):
                        notifications.append(args)
                        return subprocess.CompletedProcess(args,0)
                    def watcher():
                        return DeliveryWatch(cfg,store,lambda:True,send,director=channel)
                    watch=watcher()
                    try:
                        with patch("kit.runtime.refill.launch_info",return_value=info),patch("kit.runtime.herdr.find_director",return_value="t1"), \
                                patch("kit.runtime.refill.project_binding",return_value=binding),patch("kit.runtime.refill.dependency_graph",graph), \
                                patch("kit.runtime.refill.refresh_dependencies",partial(refresh_dependencies,clock=lambda:tick[0])), \
                                patch("kit.runtime.refill.dependency_delivery",partial(dependency_delivery,clock=lambda:tick[0],run=deliver)), \
                                patch("kit.runtime.blockers.dependency_graph",graph), \
                                patch("kit.runtime.tracker.ready_in_checkout",side_effect=lambda _,n:n in runnable):
                            watch.advance()
                            self.assertEqual(launches,[])
                            self.assertEqual(store.read()[1]["workerRefills"][original["id"]]["signal"]["kind"],signal)
                            dependency=store.read()[1]["workerRefills"][original["id"]]["dependencies"]
                            self.assertEqual(dependency["owner"],owner)
                            self.assertEqual(dependency["leaves"],[10,13])
                            self.assertEqual(dependency["release"]["11"][0]["number"],10)
                            tick[0]=dependency["due"]
                            watch.poll()
                            watch.future.result(timeout=15)
                            self.assertEqual(len(notifications),1)
                            self.assertEqual(notifications[0][:3],["hc","send","t1"])
                            self.assertEqual(notifications[0][-1],"start")
                            run("blockers","80")
                            delivery=store.read()[1]["workerRefills"][original["id"]]["dependencies"]["delivery"]
                            self.assertEqual(delivery["state"],"acknowledged")
                            watch.close()
                            watch=watcher()
                            observed.remove("t80")
                            info["state"]="finished"
                            if signal=="BLOCKED":
                                runnable.clear()
                                watch.advance()
                                self.assertEqual(launches,[])
                                self.assertEqual(store.read()[1]["workerRefills"][original["id"]]["next"],"select-replacement")
                                watch.close()
                                watch=watcher()
                                runnable.update({expected,80})
                            watch.advance()
                            self.assertEqual(launches,[expected])
                            watch.advance()
                            self.assertEqual(launches,[expected])
                            state=store.read()[1]
                            self.assertEqual(state["workerRefills"][original["id"]]["replacement"],expected)
                            self.assertEqual(state["tasks"]["80"]["stage"],"recover-development")
                            with self.assertRaises(AssertionError):
                                run("recover-development","80")
                            observed.remove("t81")
                            if extra_leaf:
                                watch.close()
                                watch=watcher()
                                watch.advance()
                                self.assertEqual(launches,[expected,13])
                                watch.advance()
                                self.assertEqual(launches,[expected,13])
                                self.assertEqual(store.read()[1]["tasks"]["80"]["stage"],"recover-development")
                                return
                            peers[80]=[]
                            runnable.add(80)
                            tick[0]+=61
                            watch.close()
                            watch=watcher()
                            watch.advance()
                            self.assertEqual(launches,[expected,80])
                            dep=store.read()[1]["workerRefills"][original["id"]]["dependencies"]
                            self.assertEqual(dep["removedEdges"],[11,12])
                            lead=run("recover-development","80")
                            self.assertEqual(lead["stage"],"issue-team")
                            self.assertEqual(run("recover-development","80")["id"],lead["id"])
                            from kit.runtime.issue_team import member_request
                            tip,live=store.read()
                            acknowledge(live,lead["id"],1,lead["terminal"])
                            store.append(tip,live)
                            recovered=member_request(channel,mailbox(cfg,receipt),live,live["actions"][lead["id"]],
                                dict(operation="dispatch-role",issue=80,role="developer",nonce="resumed-developer"))
                            self.assertEqual(recovered["interruptedWork"]["receipt"],original["id"])
                            self.assertEqual(launches,[expected,80,80])
                    finally:
                        watch.close()
                    return
                start=run("start")["bootstrap"]
                self.assertEqual((start["action"]["next"],start["action"]["issue"]),("dispatched",10))
                self.assertEqual(run("start")["bootstrap"],start)
                # Recovery fixture at the boundary after worker delivery and before the bootstrap result write.
                tip,interrupted=store.read()
                interrupted["directorBootstrap"]=dict(epoch=1,cycle=1)
                store.append(tip,interrupted)
                recovered=run("start")["bootstrap"]
                # Recovery rebuilds the missing result. Its wake is immediately due
                # at recovery time, even when delivery was in an earlier second.
                self.assertLessEqual(start["wakeAt"],recovered["wakeAt"])
                self.assertLessEqual(recovered["wakeAt"],int(time.time()))
                self.assertEqual(recovered,dict(start,wakeAt=recovered["wakeAt"]))
                self.assertEqual(launches,[10])
                runnable.update({11,12,13})
                # Task 10 WRITES shared/first.py now (its development turn is out): only a writer holds a file against #12.
                tip,writing=store.read()
                writing["actions"]["dev10"]=dict(id="dev10",issue=10,stage="development",status="acknowledged",epoch=1,terminal="t10")
                store.append(tip,writing)
                launch(13)
                launch(20)
                self.assertEqual(run("next")["reason"],"project issue cap reached")
                observed.remove("t80")
                tip,updated=store.read()
                updated["actions"]["dev81"]["status"]="settled"      # the holder's turn ended: it is idle, so its claim can be released
                updated["tasks"]["81"]["active"]=None
                release_claims(updated["tasks"]["81"],["shared/existing.py"],"reassigned","fixture-owner-reassignment")
                store.append(tip,updated)
                launch(11)
                observed.remove("t81")
                launch(30)
                observed.remove("t82")
                self.assertEqual(run("next")["next"],"no-eligible-task")
                self.assertEqual(launches,[10,13,20,11,30])
                saved=store.read()[1]["tasks"]
                self.assertTrue(all(str(n) in store.read()[1]["issueTeams"] for n in launches))
                self.assertNotIn("12",saved)
