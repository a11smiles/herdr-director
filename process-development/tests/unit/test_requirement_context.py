import unittest
from concurrent.futures import Future
from unittest.mock import Mock,patch

from kit.runtime.dispatch import Refused
from kit.runtime.requirement_context import requirement_context


class RequirementContextTests(unittest.TestCase):
    def setUp(self):
        self.binding=dict(slug="org/repo",project=dict(productOwnerLogin="Owner"))
        self.repo="https://api.github.com/repos/org/repo"
        self.children={1:[2,6],2:[3,4],3:[5]}
        self.issues={}
        for number,kind in enumerate(("Feature","Requirement","Task","Question","Question","Question"),1):
            self.issues[number]=dict(number=number,id=100+number,url=f"{self.repo}/issues/{number}",type=dict(name=kind),
                                     title=f"{kind} {number}",state="open",body="### Outcome\n\nReturn a result.\n\n"
                                     "### Acceptance criteria\n\n- [ ] 1. Return the requested value.\n")
        self.comments={4:[("Owner","Use the recorded value."),("analyst","Closed 2026-12-01.")]}
        self.edges={}
        self.size=Mock(return_value=dict(requirement=2,iteration="i",tasks=[3],questions=1,proposedCount=1,
                                        overLimit=False,otherIteration=[],ready=True))

    def read(self,args):
        path=args[-1].split("?")[0].split("/issues/")[1].split("/")
        number=int(path[0])
        if len(path)==1:
            return self.issues[number]
        if path[1]=="parent":
            return self.issues[next(parent for parent,children in self.children.items() if number in children)]
        if path[1]=="sub_issues":
            return [[self.issues[n]] for n in self.children.get(number,[])] or [[]]
        if path[1]=="comments":
            return [[dict(id=number*10+i,user=dict(login=login),body=text,created_at="2026-12-01T01:00:00Z",
                          updated_at="2026-12-01T01:00:00Z",issue_url=self.issues[number]["url"])
                     for i,(login,text) in enumerate(self.comments.get(number,[]))]]
        if path[1]=="dependencies":
            return [[self.issues[n] for n in self.edges.get(number,[])]]
        self.fail(args)

    def one_at_a_time(self):
        class Inline:
            def __init__(self,*args,**kwargs): pass
            def submit(self,function,*args,**kwargs):
                found=Future()
                try:
                    found.set_result(function(*args,**kwargs))
                except Exception as error:
                    found.set_exception(error)
                return found
            def shutdown(self,**_): pass
        return patch("kit.runtime.requirement_context.ThreadPoolExecutor",Inline)

    def observe(self,read=None):
        return requirement_context(self.binding,2,read=read or self.read,size=self.size)

    def test_split_of_existing_debt_preserves_native_debt_placement_classification(self):
        self.binding["project"]["labels"]=dict(area=["tooling"],stream=["stream:tools"])
        self.issues[2]["labels"]=[dict(name=s) for s in ("debt","tooling","stream:tools","unrelated")]
        classified=self.observe()
        self.assertEqual(classified["filing"]["labels"],["debt","stream:tools","tooling"])
        self.issues[2]["labels"].pop(0)
        ordinary=self.observe()
        self.assertEqual(ordinary["filing"]["labels"],["stream:tools","tooling"])
        self.assertNotEqual(classified["digest"],ordinary["digest"])

    def test_reading_the_tasks_side_by_side_measures_what_reading_them_one_at_a_time_does_and_asks_each_thing_once(self):
        self.children[2].append(7)
        self.issues[7]=dict(self.issues[3],number=7,id=107,url=f"{self.repo}/issues/7",title="Task 7")
        self.children[3]=[5]
        self.size.return_value=dict(self.size.return_value,tasks=[3,7])
        asked=[]
        def listed(args):
            asked.append(tuple(args))
            return self.read(args)
        together=self.observe(listed)
        with self.one_at_a_time():
            alone=self.observe()
        self.assertEqual(together,alone)
        self.assertEqual(len(asked),len(set(asked)))

    def test_a_read_that_failed_while_the_tasks_were_read_ahead_is_met_again_where_it_is_used(self):
        failed=[]
        def once_broken(args):
            if args[-1].endswith("/issues/3/comments?per_page=100") and not failed:
                failed.append(args)
                raise Refused("GitHub could not be read")
            return self.read(args)
        result=self.observe(once_broken)
        self.assertEqual((len(failed),result["tasks"][0]["number"]),(1,3))
        self.assertEqual(result["digest"],self.observe()["digest"])

    def test_complete_hierarchy_separates_direct_decisions_from_feature_questions_and_ignores_qa_ticks(self):
        result=self.observe()
        self.assertEqual(result["size"]["tasks"],[3])
        self.assertEqual(result["feature"]["number"],1)
        self.assertEqual([row["parent"] for row in result["questions"]],[2,3,1])
        answer=result["questions"][0]
        self.assertTrue(answer["resolved"])
        self.assertEqual(answer["ownerComments"][0]["body"],"Use the recorded value.")
        self.assertFalse(result["questions"][2]["resolved"])
        self.issues[3]["body"]=self.issues[3]["body"].replace("[ ]","[x]")
        self.assertEqual(self.observe()["digest"],result["digest"])
        self.issues[3]["body"]+="\n- [ ] 2. Provide an export.\n"
        self.assertNotEqual(self.observe()["digest"],result["digest"])
        self.comments[4][0]=("analyst","Use the recorded value.")
        self.assertEqual(self.observe()["questions"][0]["ownerComments"],[])

    def test_criteria_written_out_of_order_are_numbered_by_the_process_and_read_again(self):
        self.issues[3]["body"]=self.issues[3]["body"].replace("1. Return","3. Return")
        def renumber(binding,number,*,read):
            self.issues[number]["body"]=self.issues[number]["body"].replace("3. Return","1. Return")
            return True
        with patch("kit.runtime.scope_reconciliation.number_criteria",side_effect=renumber) as number:
            result=self.observe()
        number.assert_called_once()
        self.assertEqual(result["tasks"][0]["number"],3)
        with patch("kit.runtime.scope_reconciliation.number_criteria",return_value=False):
            self.issues[3]["body"]=self.issues[3]["body"].replace("1. Return","3. Return")
            with self.assertRaisesRegex(Refused,"nonsequential"):
                self.observe()

    def test_changed_or_cross_repository_children_cannot_supply_coverage(self):
        self.size.return_value["tasks"]=[]
        with self.assertRaisesRegex(Refused,"Task inventory"):
            self.observe()
        self.size.return_value["tasks"]=[3]
        self.issues[3]["url"]="https://api.github.com/repos/elsewhere/repo/issues/3"
        with self.assertRaisesRegex(Refused,"registered repository"):
            self.observe()

    def test_prerequisite_placement_and_edge_are_read_from_the_tracker_even_when_the_body_claims_mvp1(self):
        self.issues[3]["body"]+="\n### Context\n- Iteration: MVP1\n- Blocked by: #7\n"
        self.issues[3]["parent_issue_url"]=self.issues[2]["url"]
        self.issues[7]=dict(self.issues[3],number=7,id=107,url=f"{self.repo}/issues/7")
        self.children[2].append(7)
        self.size.return_value.update(tasks=[3,7],proposedCount=2,otherIteration=[7],ready=False)
        context=self.observe()
        self.assertEqual(context["tasks"][0]["dependencies"],[])
        self.assertFalse(context["size"]["ready"])
        self.edges[3]=[7]
        changed=self.observe()
        self.assertNotEqual(changed["digest"],context["digest"])
        self.assertEqual(changed["tasks"][0]["dependencies"],[
            dict(repository="org/repo",number=7,state="open",type="Task",rule="same-parent-peer")])
        self.assertEqual(changed["size"]["otherIteration"],[7])

    def test_unrelated_capacity_changes_refresh_counts_without_using_another_analyst_turn(self):
        self.binding["project"]["tracker"]=dict(iterationTaskCap=150)
        result=dict(iteration="i",durationDays=7,limit=150,assigned=120,availableSlots=30,additionalTasks=[],fits=True)
        with patch("kit.runtime.requirement_context.iteration_capacity",return_value=result):
            first=self.observe()
            result.update(assigned=121,availableSlots=29)
            second=self.observe()
            self.assertEqual(first["digest"],second["digest"])
            self.assertEqual(second["capacity"]["availableSlots"],29)
            result.update(assigned=150,availableSlots=0,additionalTasks=[3],fits=False)
            self.assertNotEqual(first["digest"],self.observe()["digest"])
