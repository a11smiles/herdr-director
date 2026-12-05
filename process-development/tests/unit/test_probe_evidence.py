import json
import unittest
from kit.runtime.dispatch import Refused
from kit.runtime.probe_evidence import assess,probe_contracts,verify_probes


class ProbeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.head="b"*40
        self.spec=dict(id="git",criterion="Observe the gate.",entry="gate",target="ref",postcondition="absent",
                       environments=["A","B"],windows=["ref","download"],actions=["TERM"],teardownActions=["KILL"],
                       prerequisites=["effective hook in clone"],redRequired=False)
        self.rows=[dict(phase="green",head=self.head,fixture="0"*64,environment=env,window=window,entry="gate",
                        target="ref",postcondition="absent",ownedTarget="owned clone/ref",observedTarget="owned clone/ref",
                        windowObserved=True,beforeTeardown=True,holds=True,observation="lock absent after exit",
                        actions=["TERM"],teardownActions=["KILL"],prerequisites=["effective hook in clone"])
                   for env in self.spec["environments"] for window in self.spec["windows"]]

    def test_any_measured_leak_dominates_missing_samples_in_both_windows(self):
        self.assertEqual(assess(self.spec,self.rows,self.head),"clean")
        self.assertEqual(assess(self.spec,self.rows[:-1],self.head),"inconclusive")
        for row in self.rows:
            defect=dict(row,windowObserved=False,holds=False,observation="owned lock still present")
            self.assertEqual(assess(self.spec,[defect],self.head),"defect")

    def test_substitutions_and_unverified_setup_leave_the_observation_inconclusive(self):
        for mutation in (dict(entry="helper"),dict(observedTarget="other ready file"),dict(prerequisites=[]),
                         dict(windowObserved=False),dict(beforeTeardown=False),dict(teardownActions=["foreign signal"]),
                         dict(actions=["KILL"]),dict(ownedTarget=""),dict(observation="")):
            with self.subTest(mutation=mutation):
                rows=[dict(self.rows[0],**mutation),*self.rows[1:]]
                self.assertEqual(assess(self.spec,rows,self.head),"inconclusive")
                with self.assertRaises(Refused):
                    verify_probes([self.spec],{"git":rows},self.head)

    def test_red_and_green_bind_the_same_public_assertion_and_fixture_on_each_required_runtime(self):
        self.spec["redRequired"]=True
        red=[dict(row,phase="red",head="a"*40,holds=False) for row in self.rows if row["window"]=="ref"]
        self.assertEqual(assess(self.spec,[*red,*self.rows],self.head),"clean")
        for variant in ([red[0]], [red[0],dict(red[1],fixture="1"*64)],
                        [red[0],dict(red[1],target="helper lock")]):
            self.assertEqual(assess(self.spec,[*variant,*self.rows],self.head),"inconclusive")
        with self.assertRaisesRegex(Refused,"unchanged"):
            assess(self.spec,[*red,*red,*self.rows],self.head)

    def test_required_probes_cannot_disappear_when_the_plan_is_revised(self):
        def plan(spec):
            return "```process-probes\n"+json.dumps([spec])+"\n```\n"
        criteria=[self.spec["criterion"]]
        saved=probe_contracts(plan(self.spec),criteria)
        self.assertEqual(saved,[self.spec])
        with self.assertRaises(Refused):
            probe_contracts("No probe.",criteria,saved)
        with self.assertRaises(Refused):
            probe_contracts(plan(dict(self.spec,id="another")),criteria,saved)

    def test_revision_cannot_replace_the_case_to_verify_with_an_easier_one(self):
        from kit.runtime.case_evidence import require_cases
        check=dict(command=["node","check.js"],expected=dict(fixture="second reindex"),verification="Exercise the second reindex.")
        spec=dict(self.spec,caseCheck=check)
        def parse(row,prior=()):
            return probe_contracts("```process-probes\n"+json.dumps([row])+"\n```",[spec["criterion"]],prior)
        prior=parse(spec)
        with self.assertRaisesRegex(Refused,"predicate"):
            parse(dict(spec,caseCheck=dict(check,expected=dict(fixture="ordinary database"))),prior)
        with self.assertRaisesRegex(Refused,"command"):
            parse(dict(spec,caseCheck=dict(check,command=[])))
        measured=dict(status="verified",owner="qa",verification=check["verification"],criterion=spec["criterion"],
                      predicate=check["expected"],observed=check["expected"])
        require_cases({"case":measured},{"case":dict(measured)})
        with self.assertRaisesRegex(Refused,"unknown"):
            require_cases({"case":measured},{"case":dict(measured,observed=dict(fixture="unrelated"))})
