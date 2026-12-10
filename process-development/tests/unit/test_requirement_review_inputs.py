import subprocess
import tempfile
import unittest
from pathlib import Path

from kit.runtime.dispatch import Refused
from kit.runtime.requirement_review import (criterion_delivery_gaps,description,indexed,question_routes,scope_conflicts,
                                            verify_prerequisites,verify_source)


class RequirementEvidenceShapeTests(unittest.TestCase):
    def test_source_citations_must_be_pinned_inside_the_checkout_and_name_a_verbatim_quote(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            def git(*args):
                return subprocess.run(["git","-C",root,*args],check=True,capture_output=True,text=True).stdout.strip()
            git("init","-q")
            (root/"a.txt").write_text("alpha beta\n")
            git("add","a.txt")
            git("-c","user.name=F","-c","user.email=f@example.invalid","commit","-qm","x")
            head=git("rev-parse","HEAD")
            ref=dict(path="a.txt",blob=git("rev-parse","HEAD:a.txt"),quote="alpha beta")
            verify_source(root,head,ref)
            for label,candidate,revision in (
                    ("not a mapping","a.txt",head),("extra field",dict(ref,more=1),head),("path not text",dict(ref,path=3),head),
                    ("short blob",dict(ref,blob="abc"),head),("short revision",ref,"abc"),("blank quote",dict(ref,quote=" "),head),
                    ("absolute path",dict(ref,path="/a.txt"),head),("parent path",dict(ref,path="../a.txt"),head),
                    ("git directory",dict(ref,path=".git/config"),head),("noncanonical path",dict(ref,path="./a.txt"),head)):
                with self.subTest(label), self.assertRaises(Refused):
                    verify_source(root,revision,candidate)

    def test_assessments_must_cover_each_expected_row_exactly_once_with_text_descriptions(self):
        self.assertEqual(indexed([dict(n=1),dict(n=2)],"n",[1,2],"Task"),{1:dict(n=1),2:dict(n=2)})
        for label,rows in (("not a list","x"),("not rows",[1]),("boolean key",[dict(n=True)]),("string key",[dict(n="1")]),
                           ("missing",[dict(n=1)]),("extra",[dict(n=1),dict(n=2),dict(n=3)]),("repeat",[dict(n=1),dict(n=1),dict(n=2)])):
            with self.subTest(label), self.assertRaises(Refused):
                indexed(rows,"n",[1,2],"Task")
        self.assertTrue(description("x"))
        for value in ("","  ",None,3,"x"*4001):
            self.assertFalse(description(value))

    def test_conflicts_and_prerequisites_refuse_malformed_claims(self):
        items={1:dict(criteria=["Return the value."]),2:dict(criteria=["Store the value."])}
        cite=lambda issue,n,quote:dict(issue=issue,criterion=n,quote=quote)
        good=dict(kind="contradiction",reason="They disagree.",citations=[cite(1,1,"Return"),cite(2,1,"Store")])
        self.assertEqual([f["issue"] for f in scope_conflicts(items,[good],{})],[1,2])
        for label,rows in (("not a list","none"),("not a row",[1]),("unknown kind",[dict(good,kind="other")]),
                           ("one citation",[dict(good,citations=[cite(1,1,"Return")])]),
                           ("citation shape",[dict(good,citations=[cite(1,1,"Return"),dict(issue=2)])]),
                           ("citation not a mapping",[dict(good,citations=[cite(1,1,"Return"),"x"])]),
                           ("same criterion twice",[dict(good,citations=[cite(1,1,"Return"),cite(1,1,"Return")])]),
                           ("quote absent",[dict(good,citations=[cite(1,1,"Return"),cite(2,1,"missing")])]),
                           ("owner without two tasks",[dict(good,kind="duplicate-owner")])):
            with self.subTest(label), self.assertRaises(Refused):
                scope_conflicts(items,rows,{1:{}})
        tasks={1:dict(criteria=["Need input."],dependencies=[]),2:dict(criteria=["Deliver input."])}
        proof=dict(consumer=1,producer=2,needs="Need input.",delivers="Deliver input.",input="input",source=dict(quote="input here"))
        for label,value in (("not a list",{}),("not a proof",[1]),("extra",[dict(proof,more=1)]),
                            ("no native edge",[proof]),("same task",[dict(proof,producer=1)]),
                            ("input absent",[dict(proof,input="other")])):
            with self.subTest(label), self.assertRaises(Refused):
                verify_prerequisites(value,tasks,"o/r",lambda s:None)
        tasks[1]["dependencies"]=[dict(number=2,rule="same-parent-peer",repository="O/R")]
        seen=[]
        verify_prerequisites([proof],tasks,"o/r",seen.append)
        self.assertEqual(seen,[proof["source"]])
        with self.assertRaises(Refused):
            verify_prerequisites([proof,proof],tasks,"o/r",seen.append)

    def test_child_coverage_and_question_applicability_refuse_malformed_rows(self):
        tasks={3:dict(criteria=["Do it."])}
        row=dict(criterion=1,expected="Seen.",implementation=[dict(task=3,criterion=1)],verification=[dict(task=3,criterion=1)],
                 existing=dict(implementation=[],verification=[]))
        self.assertEqual(criterion_delivery_gaps(2,1,row,tasks,set(),lambda s:None),[])
        for label,change in (("extra field",dict(more=1)),("existing shape",dict(existing=dict(implementation=[]))),
                             ("existing not a mapping",dict(existing=[])),
                             ("refs not a list",dict(implementation="x")),("existing not a list",dict(existing=dict(implementation="x",verification=[]))),
                             ("ref not a mapping",dict(implementation=["x"])),("ref shape",dict(implementation=[dict(task=3)])),
                             ("unknown task",dict(implementation=[dict(task=9,criterion=1)])),
                             ("criterion out of range",dict(implementation=[dict(task=3,criterion=2)])),
                             ("repeat",dict(implementation=[dict(task=3,criterion=1),dict(task=3,criterion=1)]))):
            with self.subTest(label), self.assertRaises(Refused):
                criterion_delivery_gaps(2,1,dict(row,**change),tasks,set(),lambda s:None)
        native=[dict(number=5,parent=2,resolved=True,ownerComments=[])]
        for label,answer in (("no keys",dict()),("blank reason",dict(issue=5,criteria=[],reason=" ",answer=None)),
                             ("criteria not a list",dict(issue=5,criteria=1,reason="r",answer=None)),
                             ("criterion out of range",dict(issue=5,criteria=[2],reason="r",answer=None)),
                             ("criterion repeated",dict(issue=5,criteria=[1,1],reason="r",answer=None))):
            with self.subTest(label), self.assertRaisesRegex(Refused,"Question #5|invalid Question"):
                question_routes(native,[answer],["Written."],1,"owner")


if __name__ == "__main__":
    unittest.main()
