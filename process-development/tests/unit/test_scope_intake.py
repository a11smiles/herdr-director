from datetime import datetime,timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.scope_intake import consider_row,import_finished_merge,intake_start,observe_scope,register_selected
from test_effects import MemoryStore,intake_context


class ScopeIntakeTests(unittest.TestCase):
    def test_start_rechecks_a_not_ready_pull_with_stale_qa_before_the_inventory_timer(self):
        store=MemoryStore()
        row=dict(issue=7,status="Not Ready",parent=9)
        head="a"*40
        prior=dict(pr=81,head=head,row=row,observedAt=59,
                   delivery=dict(checks="SUCCESS",draft=False,missingQa=[],qaWithoutExactHead=[1]))
        store.state.update(owner=dict(machine="m"),scopeIntake=dict(issue=15,since="2026-12-01T00:00:00+00:00"),
                           migrationInventory={"7":prior})
        task=dict(id="I",state="OPEN",createdAt="2026-11-29T00:00:00Z",closedByPullRequestsReferences=dict(totalCount=1))
        inventory=dict(next="resume-existing-pr",node="I",state="OPEN",pulls=[dict(state="OPEN",pr=81,head=head)])
        with tempfile.TemporaryDirectory() as tmp:
            result=register_selected(dict(witness=tmp+"/head",machine="m"),store,dict(slug="r"),
                dict(issues=[row],iteration="week"),[],1,lambda:True,origin="startup",
                observe=lambda *_:(task,["AC1"]),inspect=lambda *_:inventory,clock=lambda:60)
        self.assertEqual(result["next"],"resume-existing-pr")

    def test_targeted_repair_refreshes_the_existing_pr_even_with_an_unchanged_tracker_row(self):
        store=MemoryStore()
        row=dict(issue=7,status="Not Ready",parent=9)
        store.state.update(owner=dict(machine="m"),scopeIntake=dict(issue=15,since="2026-12-01T00:00:00+00:00"))
        task=dict(id="I",state="OPEN",createdAt="2026-11-29T00:00:00Z",closedByPullRequestsReferences=dict(totalCount=1))
        pull=dict(state="OPEN",pr=81,head="a"*40)
        inspect=Mock(return_value=dict(next="resume-existing-pr",node="I",state="OPEN",pulls=[pull]))
        with tempfile.TemporaryDirectory() as tmp:
            queue=dict(issues=[row],iteration="week")
            observe=lambda *_:(task,["AC1"])
            def consider(**options):
                ctx=intake_context(dict(witness=tmp+"/head",machine="m"),store,dict(slug="r"),queue,[],1,lambda:True,
                                   observe=observe,inspect=inspect,clock=lambda:60,**options)
                return consider_row(ctx,row),ctx
            first,_=consider()
            self.assertEqual(first["next"],"resume-existing-pr")
            idle,ctx=consider()
            self.assertEqual((idle,ctx.legacy,inspect.call_count),(None,[7],1))
            from kit.runtime.journal import Conflict
            append=store.append
            def busy_once(tip,state):
                store.append=append
                raise Conflict("another issue published a receipt")
            store.append=busy_once
            result,_=consider(repair_issue=7)
            self.assertEqual((result["next"],result["issue"],result["pr"]),("resume-existing-pr",7,81))
            self.assertEqual(inspect.call_count,2)

    def test_signed_registration_cannot_start_planning_before_the_first_pr_inventory(self):
        from kit.runtime.scope_intake import check_registration_target
        links=dict(totalCount=1,nodes=[dict(number=22,state="OPEN",headRefOid="a"*40)])
        task=dict(number=7,state="OPEN",body="### Acceptance criteria\n- [ ] 1. Verify output\n",
                  issueType=dict(name="Task"),closedByPullRequestsReferences=links)
        read=Mock(return_value=dict(data=dict(repository=dict(nameWithOwner="o/r",issue=task))))
        def check(observed,criteria=None):
            check_registration_target(dict(slug="o/r"),7,observed,criteria or ["Verify output"],read=read)
        with self.assertRaisesRegex(Refused,"closing PR"):
            check({})
        check(dict(pr=22,head="a"*40))
        with self.assertRaisesRegex(Refused,"closing PR"):
            check(dict(pr=22,head="b"*40))
        with self.assertRaisesRegex(Refused,"written criteria"):
            check(dict(pr=22,head="a"*40),["different"])
        links.update(totalCount=0,nodes=[])
        check({})

    def test_terminal_tracker_transition_imports_a_verified_existing_merge_without_granting_a_turn(self):
        from kit.runtime.context import recovery_brief
        store=MemoryStore()
        store.state.update(owner=dict(machine="m"),scopeIntake=dict(issue=15,since="2026-12-01T00:00:00+00:00"),
                           migrationInventory={"7":dict(pr=81,head="a"*40)})
        queue=dict(iteration="week",finished=[7],issues=[])
        merged=dict(pr=81,head="b"*40,state="MERGED")
        inspect=Mock(return_value=dict(next="verify-landed-task",pulls=[merged]))
        def imported(db,machine,binding,issue,number,head):
            self.assertEqual((machine,issue,number,head),("m",7,81,"b"*40))
            tip,state=db.read()
            state.setdefault("landedTasks",{})["7"]=dict(status="Done")
            db.append(tip,state)
            return dict(status="Done")
        def imports(claimed=(),**options):
            return import_finished_merge(intake_context(dict(machine="m"),store,dict(slug="r"),queue,claimed,1,lambda:True,
                                                        inspect=inspect,**options))
        first=imports(import_merge=imported)
        self.assertEqual((first["next"],first["status"]),("imported-merge","Done"))
        self.assertIsNone(imports([7]))
        self.assertEqual(recovery_brief(store.state)["existing_work"],[])
        self.assertFalse(store.state["actions"])
        inspect.assert_called_once()

    def test_in_progress_pr_survives_restart_and_cannot_receive_fresh_review_or_development(self):
        from kit.runtime.broker import Broker
        from kit.runtime.context import recovery_brief
        store=MemoryStore()
        store.state.update(owner=dict(machine="m"),scopeIntake=dict(issue=15,since="2026-12-01T00:00:00+00:00"))
        row=dict(issue=7,status="In Progress",parent=9)
        queue=dict(iteration="week",existing=[row],issues=[])
        head="a"*40
        existing=dict(next="resume-existing-pr",node="I",state="OPEN",pulls=[dict(state="OPEN",pr=81,head=head,
                      planRecords=[dict(minimumSpent=dict(plan=6,conformance=12))])])
        task=dict(id="I",state="OPEN",closedByPullRequestsReferences=dict(totalCount=1))
        inspect=Mock(return_value=existing)
        with tempfile.TemporaryDirectory() as tmp:
            def advance():
                return register_selected(dict(witness=tmp+"/head",machine="m"),store,dict(slug="r"),queue,[],1,lambda:True,
                                         inspect=inspect,observe=lambda *_:(task,["AC1"]))
            self.assertEqual(advance()["head"],head)
            self.assertEqual(advance()["next"],"no-eligible-task")
            inspect.assert_called_once()
            saved=recovery_brief(store.read()[1])["existing_work"][0]
            self.assertEqual((saved["pr"],saved["minimumSpent"]),(81,dict(plan=6,conformance=12)))
            self.assertFalse(store.state["actions"])
            broker=Broker("r",store,Mock(),{},lambda:100,machine="m")
            request=dict(schema=1,operation="register-task",project="r",issue=7,epoch=1,expires=101,criteria=["AC1"],
                         evidence=saved["evidence"],history={"newTask":True})
            for history in ({"newTask":True},{"plan":dict(receipts=[],complete=True,stopped=False)},{}):
                with self.assertRaises(Refused):
                    broker.apply(dict(request,history=history),"sig")
            self.assertNotIn("7",store.state["tasks"] if "tasks" in store.state else {})
            scoped=dict(request,history=dict(qa=dict(receipts=[],complete=True,stopped=False)),
                        source=dict(ref="refs/pull/81/head",revision=head))
            signed=broker.apply(scoped,"sig")
            self.assertEqual(signed["next"],"resume-existing-pr")
            self.assertEqual(broker.apply(scoped,"sig"),signed)
            self.assertNotIn("7",store.state.get("tasks",{}))
            self.assertEqual(store.state["migrationInventory"]["7"]["registration"]["historyBaseline"]["remaining"]["plan"],0)
            with self.assertRaises(Refused):
                broker.apply(dict(scoped,criteria=["different criterion"]),"sig")
            # A force-push can change the original PR while its tracker row still says In Progress.
            queue["existing"]=[dict(row,closingPulls=dict(totalCount=1,nodes=[dict(number=81,headRefOid="b"*40)]))]
            existing["pulls"][0]["head"]="b"*40
            existing["pulls"][0]["planRecords"]=[]
            changed=advance()
            self.assertEqual(changed["minimumSpent"],saved["minimumSpent"])
            self.assertEqual(changed["head"],"b"*40)
            self.assertEqual(changed["registration"]["source"]["revision"],head)

    def test_selection_preserves_unknown_history_and_registers_a_later_planned_task_once(self):
        store=MemoryStore()
        store.state["owner"]=dict(machine="m")
        since=datetime(2026,12,1,tzinfo=timezone.utc)
        cutoff=intake_start(store,"m",1,lambda:True,clock=lambda:since,latest=lambda _:3,hold_existing=True)
        self.assertEqual(intake_start(store,"m",1,lambda:True,clock=Mock(side_effect=AssertionError)),cutoff)
        board=dict(iteration="current",issues=[dict(issue=i,status="Planned",parent=9) for i in (3,4)])
        binding=dict(slug="r",root="/checkout",project=dict(director=dict(settings=dict(holdExistingBacklog=True))))
        def observe(_,row):
            day=1 if row["issue"]==3 else 2
            return dict(createdAt=f"2026-12-0{day}T00:00:00Z",closedByPullRequestsReferences=dict(totalCount=0)),["one"]
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(witness=tmp+"/head",machine="m")
            def select(claimed=(),enabled=lambda:True):
                return register_selected(cfg,store,binding,board,claimed,1,enabled,observe=observe,ready=lambda *_:True)
            with self.assertRaises(Refused):
                select(enabled=lambda:False)
            result=select()
            self.assertEqual((result["next"],result["issue"]),("dispatch",4))
            task=store.state["tasks"]["4"]
            self.assertEqual(task["historyBaseline"]["remaining"]["plan"],5)
            self.assertTrue((Path(tmp)/"head.scope-evidence"/task["scope_evidence"]).is_file())
            self.assertEqual(select({4})["issues"],[3])
            self.assertNotIn("3",store.state["tasks"])

    def test_scope_must_match_the_selected_task_parent_and_exact_numbered_criteria(self):
        row=dict(issue=4,parent=9,item="item",project="P",iteration="A",status="Planned")
        task=dict(id="I",number=4,state="OPEN",issueType=dict(name="Task"),
                  repository=dict(nameWithOwner="o/r"),
                  parent=dict(number=9,repository=dict(nameWithOwner="o/r")),
                  body="### Acceptance criteria\n- [ ] 1. Verify output\n")
        def read(iterations=True):
            tracker=dict(statusField="Status")
            if iterations:
                tracker["iterationField"]="Iteration"
            binding=dict(slug="o/r",project=dict(tracker=tracker))
            return observe_scope(binding,row,read=Mock(return_value={"data":{
                                 "node":dict(id="item",isArchived=False,project=dict(id="P"),status=dict(name="Planned"),
                                             iteration=dict(iterationId="A") if iterations else None,content=task)}}))
        self.assertEqual(read()[1],["Verify output"])
        row["iteration"]=None
        self.assertEqual(read(False)[1],["Verify output"])
        row["iteration"]="A"
        task["body"]=task["body"].replace("1.","3.")
        from kit.runtime.review_repair import RepairCriteriaMissing
        with self.assertRaises(RepairCriteriaMissing):
            read()
        task["parent"]["number"]=10
        with self.assertRaisesRegex(Refused,"parent changed"):
            read()
