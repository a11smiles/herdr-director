import os
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.scope_reconciliation import narrow_body
from kit.runtime.debt_filing import file_native
from kit.runtime.dispatch import Refused
from kit.runtime.planning_filing import atomic_item
from kit.runtime.requirement_context import native
from test_matrix_tools import BASELINE,DEVELOPMENT


class NativeAmendmentTests(unittest.TestCase):
    def native_writer(self,root):
        archive=root/"writer.tar"
        subprocess.run(["git","-C",os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive","--output="+str(archive),
                        BASELINE,".claude/scripts",".claude/hooks/lib",".process"],check=True)
        subprocess.run(["tar","-xf",archive,"-C",root],check=True)
        scripts=root/".claude/scripts"
        shutil.copyfile(DEVELOPMENT/"integration/multipli/.claude/scripts/new_issue.py",scripts/"new_issue.py")
        with patch.object(sys,"path",sys.path.copy()),patch.dict(sys.modules):
            return runpy.run_path(str(scripts/"tests/run_new_issue.py"))

    def test_planned_requirement_reproduces_native_future_or_backlog_placement_before_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture=self.native_writer(Path(tmp))
            fake=fixture["fake"]
            for iteration,expected in (("MVP1","MVP2"),("MVP4","MVP4"),(None,None)):
                with self.subTest(iteration=iteration):
                    state=fake.scenario([dict(fake.item(500,"Planned"),iteration=iteration)],
                          rest_issues=fixture["known"](**{"500":fake.sub(500,kind="Feature")}))
                    result,_=fixture["run"](state,args=["--check-requirement-placement",fixture["TITLE"],"{body}",
                                               "Todo",*fixture["REQUIREMENT"],"--tasks","2"])
                    self.assertEqual(result.code,0,result.err)
                    self.assertEqual(json.loads(result.out),dict(iteration=expected))
                    self.assertFalse(any(command[:2]==["issue","create"] for command in result.calls))

    def test_native_planner_writer_changes_only_open_todo_and_reads_back_current_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.native_writer(root)
            scripts=root/".process/scripts"
            shutil.copy2(DEVELOPMENT/"kit/scripts/set_status.py",scripts/"set_status.py")
            for module in ("train_project.py","board.py","gh_process.py","agent_logs.py"):  # set_status.py imports these
                shutil.copy2(DEVELOPMENT/"kit/scripts"/module,scripts/module)
            with patch.object(sys,"path",sys.path.copy()),patch.dict(sys.modules):
                fixture=runpy.run_path(str(scripts/"tests/run_set_status.py"))
            for initial,state,expected in (("Todo","open","Planned"),("In Progress","open","In Progress"),("Todo","closed","Todo")):
                with self.subTest(initial=initial,state=state):
                    board=fixture["scenario"]([fixture["item"](5,initial)],rest_issues={"5":fixture["sub"](5,state=state,kind="Feature")})
                    result=fixture["run"](["--plan-if-todo","5"],board,command=str(root/".claude/scripts/set-status.sh"))
                    self.assertEqual(result.code,0,result.err)
                    self.assertIn("#5 Status: "+expected,result.out)
                    changes=[c for c in result.calls if c[:2]==["project","item-edit"]]
                    self.assertEqual(len(changes),int(expected!=initial))

    def test_planning_proposal_passes_native_task_template_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            fixture=self.native_writer(root)
            binding=dict(root=str(root),project=dict(scripts=dict(newIssue=".claude/scripts/new-issue.sh")))
            proposal=dict(title=fixture["TITLE"],body=fixture["task_body"]())
            fields=dict(milestone="MVP1",labels=["area:tooling","stream:tools"])
            self.assertIn("then a result",atomic_item(proposal))
            file_native(binding,"receipt",fields,"Task",500,proposal,check_only=True,planning=True)
            proposal["body"]=proposal["body"].replace(fixture["TICK"],"")
            with self.assertRaises(Refused):
                file_native(binding,"receipt",fields,"Task",500,proposal,check_only=True,planning=True)

    def test_split_sibling_bodies_keep_the_original_criteria_in_the_native_requirement_template(self):
        from kit.runtime.requirement_split import sibling_scopes
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.native_writer(root)
            binding=dict(root=str(root),project=dict(scripts=dict(newIssue=".claude/scripts/new-issue.sh")))
            words=["Given a record, when read, then the stored value is returned.",
                   "Given an expired record, when processed, then the record is archived."]
            context=dict(requirement=dict(number=19,criteria=words))
            partition=dict(feature=500,groups=[dict(outcome="Return the stored value",criteria=[1],tasks=[20]),
                                               dict(outcome="Archive an expired record",criteria=[2],tasks=[21])])
            scopes=sibling_scopes(context,partition)
            for row in scopes:
                fields=dict(milestone="MVP1",labels=["area:tooling","stream:tools"],tasks=row["tasks"])
                file_native(binding,"receipt",fields,"Requirement",500,row,check_only=True,planning=True)
            self.assertEqual([native("criteria.py")["parse"](r["body"])[0]["text"] for r in scopes],words)

    def test_native_scope_edit_uses_one_title_and_body_update_and_preserves_an_intervening_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.native_writer(root)
            script=root/".claude/scripts/edit_issue.py"
            shutil.copyfile(DEVELOPMENT/"integration/multipli/.claude/scripts/edit_issue.py",script)
            with patch.object(sys,"path",sys.path.copy()),patch.dict(sys.modules):
                command=runpy.run_path(str(script))
            before=dict(title="Both behaviors",body="Two outcomes")
            after=dict(title="First behavior",body="One outcome")
            issue=dict(before,number=5,type=dict(name="Requirement"))
            mutations=[]
            def gh(*args,**kw):
                if args[0]=="api":
                    return issue.copy()
                self.assertEqual(args[:3],("issue","edit","5"))
                issue.update(title=args[args.index("--title")+1],body=Path(args[args.index("--body-file")+1]).read_text())
                mutations.append(issue.copy())
            path=root/"change.json"
            path.write_text(json.dumps(dict(before=before,after=after)))
            with patch.object(command["set_status"],"gh",side_effect=gh):
                self.assertEqual(command["main"](["scope","5",str(path)]),0)
                self.assertEqual(command["main"](["scope","5",str(path)]),0)
                issue["body"]="Owner's later decision"
                self.assertEqual(command["main"](["scope","5",str(path)]),2)
            self.assertEqual(len(mutations),1)
            self.assertEqual(issue["body"],"Owner's later decision")

    def test_native_body_writer_preserves_the_ba_amendment_and_reads_back_only_the_remaining_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            tar=root/"native.tar"
            subprocess.run(["git","-C",os.environ["PROCESS_VETTING_MULTIPLI_CLONE"],"archive","--output="+str(tar),
                            BASELINE,".claude/scripts",".claude/hooks/lib",".process"],check=True)
            subprocess.run(["tar","-xf",tar,"-C",root],check=True)
            scripts=root/".claude/scripts"
            for name in ("edit_issue.py","new_issue.py"):
                shutil.copyfile(DEVELOPMENT/"integration/multipli/.claude/scripts"/name,scripts/name)
            with patch.object(sys,"path",sys.path.copy()),patch.dict(sys.modules):
                fixture=runpy.run_path(str(scripts/"tests/run_edit_issue.py"))
            old="### Outcome\n\nRecord the first signal.\n\n### Acceptance criteria\n\n- [ ] 1. Record SIGINT.\n- [ ] 2. Verify a second signal.\n\n### Context\n\nKeep the handwritten note.\n"
            packet=dict(task=5,repository="fixture/project",revision="a"*40,
                        criteria=[dict(number=c["number"],text=c["text"]) for c in native("criteria.py")["parse"](old)])
            rows=[dict(criterion=c["number"],text=c["text"],status="delivered" if i==0 else "outstanding",
                       remaining=None if i==0 else c["text"],reason="The first signal is recorded.",
                       implementation=[dict(path="signals.py")] if i==0 else [],
                       verification=[dict(path="test_signals.py")] if i==0 else [],inFlight=[]) for i,c in enumerate(packet["criteria"])]
            updated=narrow_body(old,packet,dict(criteria=rows),"c"*64)
            result,_=fixture["run"](fixture["issues"](),["body","5","{body}"],body=updated)
            self.assertEqual(result.code,0,result.err)
            body=result.final["rest_issues"]["5"]["body"]
            self.assertEqual(body,updated)
            self.assertEqual(native("criteria.py")["parse"](body),[dict(number=1,text="Verify a second signal.",ticked=False)])
            self.assertIn("Keep the handwritten note.",body)
