import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.product_questions import advance_question_filing,open_question
from test_effects import MemoryStore


class QuestionFilingTests(unittest.TestCase):
    def test_native_placement_precedes_creation_and_retries_preserve_the_answered_issue(self):
        store=MemoryStore()
        store.state["owner"]={"machine":"m"}
        binding={"slug":"r","project":{"labels":{"area":["profile"],"stream":["stream:web"],"question":"question"}}}
        report=dict(parent=20,title="Which fixture label is public?",body="### Question\nWhich label is public?")
        parent=dict(number=20,state="open",type={"name":"Requirement"},milestone={"title":"Future"},
                    labels=[{"name":name} for name in ("profile","stream:web","enhancement")])
        rows=[]
        read=lambda args:[rows] if "--paginate" in args else parent
        with tempfile.TemporaryDirectory() as tmp:
            cfg=dict(machine="m",witness=tmp+"/head")
            digest=save_bytes(Path(tmp)/"head.incidental-evidence",json.dumps(report).encode())
            store.state["productQuestions"]={"key":dict(status="pending",digest=digest,issue=7)}
            acquired=Mock(return_value=(7,{}))
            def create(binding,parent,fields,body,*,kind):
                rows.append(dict(number=31,body=body,type={"name":kind},user={"id":7}))
            writer=Mock(side_effect=create)
            place=Mock(side_effect=Refused("current iteration"))
            def native(binding,key,spec,kind,parent,body):
                self.assertEqual((parent,kind),(20,"Question"))
                self.assertEqual(spec["labels"],["profile","question","stream:web"])
                return open_question(cfg,store,binding,key,spec,lambda:True,read=read,prepare=acquired,
                                     send=writer,placement=place)["number"]
            def advance():
                advance_question_filing(cfg,store,binding,"key",lambda:True,native,read=read)
            with self.assertRaisesRegex(Refused,"current iteration"):
                advance()
            writer.assert_not_called()
            acquired.assert_not_called()
            place.side_effect=None
            advance()
            tip=store.tip
            advance()
            writer.assert_called_once()
            self.assertEqual((store.tip,store.state["productQuestions"]["key"]["number"]),(tip,31))
            self.assertFalse(store.state.get("questions"))


class QuestionFilingDirtyDataTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.state["owner"] = {"machine": "m"}
        self.binding = {"slug": "r", "project": {"labels": {"question": "question"}}}
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(machine="m", witness=temp.name + "/head")
        digest = save_bytes(Path(temp.name) / "head.incidental-evidence",
                            json.dumps(dict(parent=20, title="Which?", body="### Question\nWhich?")).encode())
        self.store.state["productQuestions"] = {"key": dict(status="pending", digest=digest, issue=7)}

    def test_a_closed_parent_drops_the_question_and_it_holds_nothing(self):
        read = lambda args: dict(number=20, state="closed", type={"name": "Requirement"}, labels=[])
        advance_question_filing(self.cfg, self.store, self.binding, "key", lambda: True, self.fail, read=read)
        row = self.store.state["productQuestions"]["key"]
        self.assertEqual((row["status"], row["applied"]), ("dropped", True))
        tip = self.store.tip
        advance_question_filing(self.cfg, self.store, self.binding, "key", lambda: True, self.fail, read=read)
        self.assertEqual(self.store.tip, tip)

    def test_a_parent_without_a_milestone_takes_its_parents(self):
        from kit.runtime.product_questions import question_spec
        def read(args):
            if args[-1].endswith("/parent"):
                return dict(number=10, milestone={"title": "MVP1"})
            return dict(number=20, state="open", type={"name": "Requirement"}, labels=[])
        _, spec = question_spec(self.binding, dict(parent=20, title="t", body="### Question\nq"), read)
        self.assertEqual(spec["milestone"], "MVP1")
