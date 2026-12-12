import contextlib
import io
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from kit.runtime.director import retire
from kit.runtime.dispatch import Refused
from kit.runtime.task_links import attach,link_task
from test_effects import MemoryStore


class ProjectLinkTests(unittest.TestCase):
    def test_new_planned_task_has_native_iteration_before_coverage_checks_status(self):
        root=Path(__file__).resolve().parents[2]/"integration/multipli"
        actual={}
        status=SimpleNamespace(QUESTION_LABEL="question",REPOSITORY="o/r",Failure=ValueError,
                               TRACKER=dict(requirementCoverage=True))
        def check(number,value):
            self.assertEqual(actual,{"iteration":"current"})
            actual["status"]=value
            return 0
        status.set_status=check
        with patch.dict(sys.modules,dict(set_status=status,state=SimpleNamespace(),edit_issue=SimpleNamespace())), \
                patch.object(sys,"path",sys.path.copy()):
            settle=runpy.run_path(str(root/".claude/scripts/new_issue.py"))["settle"]
        writes=Mock(side_effect=lambda project,number,target:actual.update(iteration=target))
        fields=Mock(return_value=0)
        with patch.dict(settle.__globals__,dict(set_iteration=writes,check_fields=fields)):
            self.assertEqual(settle(3,"fixture",SimpleNamespace(status="Planned",kind="Task"),{},"P","current"),0)
        writes.assert_called_once_with("P",3,"current")
        fields.assert_called_once_with(3,"fixture",{},"P",None)

    def test_recovered_question_keeps_the_owners_answered_status(self):
        root=Path(__file__).resolve().parents[2]/"integration/multipli"
        status=SimpleNamespace(QUESTION_LABEL="question",REPOSITORY="o/r",Failure=ValueError,
                               status_ids=lambda _:["board"],PROJECT=2,RateLimited=TimeoutError)
        with patch.dict(sys.modules,dict(set_status=status,state=SimpleNamespace(),edit_issue=SimpleNamespace())), \
                patch.object(sys,"path",sys.path.copy()):
            native=runpy.run_path(str(root/".claude/scripts/new_issue.py"))
        with tempfile.TemporaryDirectory() as tmp:
            body=Path(tmp)/"body"
            body.write_text("### Question\nWhich fixture label is public?")
            spec=native["Spec"]("Fixture labels",str(body),"Asked","Question","Later",["question"],4,[],body.read_text(),None,None)
            parent=native["Parent"](4,"Requirement","Later")
            fields=Mock(return_value=0)
            stubs=dict(local_spec=lambda args:(spec,0,""),reported=lambda fn:fn(),validate_remote=Mock(),read_parent=lambda _:parent,
                       read_blockers=lambda *_:([],[]),plan_iteration=lambda *_:(None,"backlog",None,[],None),
                       removal_lines=lambda *_:[],read_back=lambda _:{"Status":"Answered"},check_fields=fields,
                       settle=Mock(side_effect=AssertionError),create_issue=Mock(side_effect=AssertionError))
            response=Mock(return_value=SimpleNamespace(returncode=0,stdout=json.dumps(dict(number=14,token="b"*48))))
            main=native["main"]
            with patch.dict(main.__globals__,stubs),patch("subprocess.run",response),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--product-question","a"*64,"fixture"]),0)
            self.assertEqual(response.call_args.args[0][1:],["create-question","--project",root])
            self.assertEqual(fields.call_args.args[2]["Status"],"Answered")
            self.assertTrue(fields.call_args.args[2]["Body"].startswith("<!-- process-question:"))

    def test_native_debt_filing_keeps_first_placement_when_a_retry_crosses_capacity(self):
        root=Path(__file__).resolve().parents[2]/"integration/multipli"
        status=SimpleNamespace(QUESTION_LABEL="question",REPOSITORY="o/r",Failure=ValueError,
                               status_ids=lambda _:["board"],PROJECT=2,RateLimited=TimeoutError)
        with patch.dict(sys.modules,dict(set_status=status,state=SimpleNamespace(),edit_issue=SimpleNamespace())), \
                patch.object(sys,"path",sys.path.copy()):
            native=runpy.run_path(str(root/".claude/scripts/new_issue.py"))
        with tempfile.TemporaryDirectory() as tmp:
            body=Path(tmp)/"body"
            body.write_text("### Acceptance criteria\n- [ ] 1. The improvement is observable.\n")
            spec=native["Spec"]("Improvement",str(body),"Todo","Requirement","Later",["debt"],4,[],body.read_text(),2,10)
            parent=native["Parent"](4,"Feature","Later")
            settle=Mock(return_value=0)
            field=dict(id="I")
            stubs=dict(validate_remote=Mock(),read_parent=lambda _:parent,read_blockers=lambda *_:([],[]),
                       plan_iteration=lambda *_:("Future B","debt",("I","B"),[],None),removal_lines=lambda *_:[],
                       make_links=Mock(),iteration_moves=lambda *_:[],settle=settle,naming=lambda links,fn:fn(),furthest_feature=Mock(return_value=0),
                       iteration_field=lambda:field,iterations=lambda _:[],is_current=lambda *_:False,
                       iteration_ids=lambda _,name:("I","A"),create_issue=Mock(side_effect=AssertionError))
            received=Mock(return_value=SimpleNamespace(returncode=0,stdout=json.dumps(dict(number=14,token="b"*48,
                          reuse=False,iteration="Future A"))))
            file=native["new_issue"]
            with patch.dict(file.__globals__,stubs),patch.dict("os.environ",PROCESS_DEBT_FINDING="a"*64), \
                    patch("subprocess.run",received),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(file(spec),0)
            self.assertEqual(received.call_args.args[0][1:],["create-debt","--project",root])
            self.assertEqual(json.loads(received.call_args.kwargs["input"])["proposal"]["iteration"],"Future B")
            expected=settle.call_args.args[3]
            self.assertEqual((expected["Iteration"],expected["Status"],expected["Blocked-by"]),("Future A","Todo",[]))
            self.assertTrue(expected["Body"].startswith("<!-- process-debt:"))
            normal=spec._replace(labels=["tooling"])
            with patch.dict(file.__globals__,dict(stubs,read_back=lambda _:dict(Status=None))), \
                    patch.dict("os.environ",PROCESS_PLANNED_REQUIREMENT="a"*64),patch("subprocess.run",received), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(file(normal),0)
            self.assertEqual(received.call_args.args[0][1:],["create-requirement","--project",root])
            self.assertTrue(settle.call_args.args[3]["Body"].startswith("<!-- process-planning:"))
            main=native["main"]
            with patch.dict(main.__globals__,dict(local_spec=lambda args:(spec,0,""),reported=Mock(side_effect=AssertionError))):
                self.assertEqual(main(["--check-only","fixture"]),0)

    def test_native_task_filing_uses_the_original_parent_iteration_and_resumes_missing_blockers(self):
        root = Path(__file__).resolve().parents[2] / "integration/multipli"
        status = SimpleNamespace(QUESTION_LABEL="question", REPOSITORY="o/r", Failure=ValueError,
                                 status_ids=lambda _: ["board"], PROJECT=2, RateLimited=TimeoutError,
                                 api_listing=lambda _: [dict(number=5)])
        editor = SimpleNamespace(link=Mock())
        with patch.dict(sys.modules, dict(set_status=status, state=SimpleNamespace(), edit_issue=editor)), \
                patch.object(sys, "path", sys.path.copy()):
            native = runpy.run_path(str(root/".claude/scripts/new_issue.py"))
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp)/"body.md"
            body.write_text("written criterion")
            spec = native["Spec"]("one", str(body), "Todo", "Task", "MVP", ["tools"], 40, [5,6],
                                  body.read_text(), None, None)
            parent = native["Parent"](40, "Requirement", "current")
            blockers = [SimpleNamespace(number=n) for n in spec.blockers]
            settle = Mock(return_value=0)
            stubs = dict(validate_remote=Mock(), read_parent=lambda _:parent, read_blockers=lambda *_:(blockers, []),
                         boundary=lambda *_:([5,6], [], None), plan_iteration=lambda *_:("current", "inherit", ("field","it"), [], None),
                         removal_lines=lambda *_:[], naming=lambda links,f:f(), settle=settle,
                         make_links=Mock(), iteration_moves=lambda *_:[], create_issue=Mock(side_effect=AssertionError))
            token = "d"*48
            response = SimpleNamespace(returncode=0, stdout=json.dumps(dict(number=43, parent=40, token=token)))
            filed = []
            with patch.dict(native["new_issue"].__globals__, stubs), patch("subprocess.run",return_value=response) as run, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(native["new_issue"](spec,filed), 0)
            self.assertEqual(filed, [43])
            self.assertEqual(run.call_args.args[0][1:], ["create-task","--project",root,"--requirement","40"])
            self.assertEqual(json.loads(run.call_args.kwargs["input"])["blockers"],[5,6])
            self.assertEqual(json.loads(run.call_args.kwargs["input"])["expectedIteration"],"it")
            self.assertEqual(settle.call_args.args[3]["Body"], "<!-- process-task:"+token+" -->\n\nwritten criterion")
            self.assertEqual(settle.call_args.args[-2:], ("board",("field","it")))
            editor.link.assert_called_once_with("blocked-by",43,6)
            with patch("subprocess.run", side_effect=FileNotFoundError), \
                    self.assertRaisesRegex(status.Failure, "Requirement Task creation could not start"):
                native["create_requirement_task"](spec, {}, None)
            delivered=dict(settle.call_args.args[3],Status="In Progress")
            settle.reset_mock()
            with patch.dict(native["new_issue"].__globals__,dict(stubs,read_back=lambda n:delivered)), \
                    patch.dict("os.environ",PROCESS_RESUME_PLANNED_TASK="1"),patch("subprocess.run",return_value=response), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(native["new_issue"](spec),0)
            settle.assert_not_called()
            fallback=native["Parent"](1945,"Task",None)
            with patch.dict(native["new_issue"].__globals__,dict(stubs,read_parent=lambda _:fallback)), \
                    self.assertRaisesRegex(native["Refusal"],"#1945.*Task"):
                native["new_issue"](spec._replace(parent=1945,blockers=[]))

    def test_reparent_moves_the_existing_task_in_one_host_write(self):
        read = Mock(side_effect=[dict(number=9, id=91, type=dict(name="Task")), {}])
        attach(dict(slug="o/r"), 8, 9, read=read)
        self.assertEqual(read.call_args.args[0], ["api", "--method", "POST", "repos/o/r/issues/8/sub_issues",
                                                  "-F", "sub_issue_id=91", "-F", "replace_parent=true"])

    def test_new_requirement_with_eleven_planned_tasks_is_refused_before_tracker_access(self):
        root = Path(__file__).resolve().parents[2] / "integration/multipli"
        status = SimpleNamespace(QUESTION_LABEL="question", REPOSITORY="o/r", REFUSALS={}, Failure=ValueError)
        reader = SimpleNamespace(read_source=lambda _: "body", UsageError=ValueError)
        with patch.dict(sys.modules, dict(set_status=status, state=reader, edit_issue=SimpleNamespace())), \
                patch.object(sys, "path", sys.path.copy()):
            main = runpy.run_path(str(root / ".claude/scripts/new_issue.py"))["main"]
        with patch.dict(main.__globals__, kinds=lambda: ("Requirement",), task_cap=lambda *_: 50), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            status.PROJECT_FILE = "/unused/project.json"
            code = main(["work", "body.md", "Todo", "--kind", "Requirement", "--label", "tools",
                         "--milestone", "MVP", "--parent", "7", "--tasks", "11"])
        self.assertEqual(code, 2)
        self.assertIn("split", errors.getvalue())

    def test_normal_edit_routes_only_requirement_task_links_through_the_broker(self):
        root=Path(__file__).resolve().parents[2]/"integration/multipli"
        def reported(_name,call,_errors):
            return call()
        status=SimpleNamespace(REPOSITORY="o/r",QUESTION_LABEL="question",gh=Mock(),Failure=ValueError,reported=reported,
                               api_listing=lambda *_:[dict(number=8)],type_name=lambda row,_:row["type"]["name"])
        with patch.dict(sys.modules,dict(set_status=status,edit_issue=SimpleNamespace(),state=SimpleNamespace())), \
                patch.object(sys,"path",sys.path.copy()):
            sys.modules["new_issue"]=SimpleNamespace(**runpy.run_path(str(root/".claude/scripts/new_issue.py")))
            main=runpy.run_path(str(root/".claude/scripts/edit_issue.py"))["main"]
        reply=SimpleNamespace(returncode=0,stdout=json.dumps(dict(requirement=7,task=8,linked=True)))
        parent=dict(id=71,type=dict(name="Requirement"))
        child=dict(id=81,type=dict(name="Task"))
        with patch("subprocess.run",return_value=reply) as broker,contextlib.redirect_stdout(io.StringIO()):
            status.gh.side_effect=[parent,child]
            self.assertEqual(main(["sub-issue","7","8"]),0)
            self.assertEqual(broker.call_args.args[0][1:],["link-task","--project",root,"--requirement","7","--task","8"])
            status.gh.side_effect=[parent,dict(child,type=dict(name="Question")),{}]
            self.assertEqual(main(["sub-issue","7","8"]),0)
            broker.assert_called_once()
            self.assertIn("POST",status.gh.call_args.args)
            status.gh.side_effect=[dict(parent,type=dict(name="Task")),child]
            with contextlib.redirect_stderr(io.StringIO()) as error:
                self.assertEqual(main(["sub-issue","7","8"]),2)
            self.assertIn("#7 is Task",error.getvalue())
            self.assertEqual(status.gh.call_args.args,("api","repos/o/r/issues/8"))

    def test_interrupted_attachment_is_reconciled_before_a_competing_eleventh_task(self):
        store=MemoryStore()
        store.state["owner"]=dict(machine="m",terminal="t1")
        tasks=set(range(1,10))
        def measure(_,parent,*,adding):
            return dict(tasks=sorted(tasks),otherIteration=[],overLimit=len(tasks|{adding})>10)
        def write(_,parent,child):
            tasks.add(child)
            raise OSError("lost write response")
        writer=Mock(side_effect=write)
        with tempfile.TemporaryDirectory() as tmp:
            def submit(child):
                return link_task(dict(witness=tmp+"/head",machine="m"),store,dict(slug="r"),30,child,
                                 lambda:True,measure=measure,write=writer)
            with self.assertRaises(OSError):
                submit(10)
            with self.assertRaisesRegex(Refused,"outstanding Requirement"):
                retire(store.state,"m","t1","other")
            with self.assertRaisesRegex(Refused,"splitting"):
                submit(11)
            self.assertTrue(submit(10)["linked"])
            self.assertEqual(store.state["pendingTaskLinks"],{})
            writer.assert_called_once()
