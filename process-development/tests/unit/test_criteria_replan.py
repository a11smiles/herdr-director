"""A Task whose written criteria changed after its plan was approved goes back to its plan by the process itself."""
import runtime_loaded  # noqa: F401
import json
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from kit.runtime import criteria_replan, native_plan_record

PLAN = ("## Criterion 1\n> Return the result.\nBuild it.\n\n## Scope\n- `a.py`\n- `b.py`\n")
OLD = ["Return the result."]
NEW = ["Return the result.", "Given the pages, when compared with the prototype, then they match."]


def state(**task):
    return dict(epoch=1, project="o/r", owner=dict(machine="m"), landedTasks={},
                stages={"123/refinement": ["r1"], "123/plan": ["p1", "p2"]},
                actions={key: dict(id=key, issue=123, status="settled") for key in ("r1", "p1", "p2")},
                tasks={"123": dict(dict(stage="development", active=None, criteria=list(OLD), approvedPlan="d" * 64,
                                        artifact="delivered", resources=dict(files=["a.py", "b.py"], sql=False, heavy=False)), **task)})


class CriteriaChangeTests(unittest.TestCase):
    def test_the_change_is_the_exact_difference_of_the_numbered_criteria_and_renumbering_is_none(self):
        added, changed, removed = criteria_replan.changes(OLD, NEW)
        self.assertEqual((added, changed, removed), ([(2, NEW[1])], [], []))
        self.assertEqual(criteria_replan.changes(["A", "B"], ["B2", "A"])[0:2], ([(1, "B2")], []))
        text = criteria_replan.difference(["A", "B"], ["A", "C"])
        self.assertEqual(text, 'Changed criterion 2: was "B"; now "C"')
        self.assertEqual(criteria_replan.difference(["A", "B"], ["A"]), "Removed criterion 2 (it read: B)")
        self.assertEqual(criteria_replan.changes(["A  b", "2. C"], ["A b", "C"]), ([], [], []))

    def test_the_approved_plan_is_superseded_and_the_new_plan_is_credited_and_briefed_without_a_ruling(self):
        live = state()
        decision, said = criteria_replan.apply(live, 123, NEW, 50, read_plan_text=lambda digest: PLAN, machine="m")
        task = live["tasks"]["123"]
        self.assertEqual((task["stage"], task["criteria"], task["scopeDecision"], "approvedPlan" in task, task["artifact"]),
                         ("plan", NEW, decision, False, "delivered"))
        self.assertEqual(task["scopeDecisions"][decision]["resources"]["files"], ["a.py", "b.py"])
        self.assertEqual(task["processFaultTurns"], ["r1", "p1", "p2"])
        self.assertIn("Added criterion 2: " + NEW[1], said)
        self.assertIn(said, criteria_replan.brief(task))
        self.assertNotIn("governorRulings", task)
        self.assertFalse(criteria_replan.returns(task, NEW))

    def test_only_an_idle_approved_task_with_different_criteria_is_returned(self):
        for name, task, found in (("same criteria", {}, OLD), ("renumbered", {}, ["1. Return the  result."]),
                                  ("a turn is out", dict(active="x"), NEW), ("no approved plan", dict(approvedPlan=None), NEW)):
            with self.subTest(name):
                self.assertFalse(criteria_replan.returns(state(**task)["tasks"]["123"], found))
        self.assertTrue(criteria_replan.returns(state()["tasks"]["123"], NEW))


class StartRefusalTests(unittest.TestCase):
    def run_child(self, parsed, recorded):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "project_plan.py"
            program.write_text("def fetch_issue(root, issue): return 'Task', 'body'\n"
                               f"def parse_criteria(issue, body): return {parsed!r}\n")
            request = dict(root=tmp, tree=str(Path(tmp) / "task"), program=str(program), issue=123, criteria=recorded)
            reply = subprocess.run([sys.executable, "-I", "-B", native_plan_record.__file__], input=json.dumps(request),
                                   text=True, capture_output=True, timeout=10)
            return reply.returncode, json.loads(reply.stdout)

    def test_the_refusal_carries_the_current_criteria_and_numbering_is_not_a_change(self):
        code, out = self.run_child([(1, "Return the result."), (2, "Match it.")], OLD)
        self.assertEqual((code, out["changedCriteria"]), (2, ["Return the result.", "Match it."]))
        self.assertTrue(native_plan_record.same_criteria(["Return the result."], ["1. Return the  result."]))
        self.assertFalse(native_plan_record.same_criteria(OLD, NEW))


class ReplanTotal(unittest.TestCase):
    def test_an_unreadable_plan_archive_leaves_the_start_to_its_bound_and_never_aborts_the_pass(self):
        from types import SimpleNamespace
        from kit.runtime.task_publication import TaskPublication
        live = state()
        turn = SimpleNamespace(key="123", issue=123, task=live["tasks"]["123"], witness=Path("/nowhere/w"),
                               fence=lambda: (1, live))
        service = SimpleNamespace(cfg=dict(machine="m"), store=None)
        import kit.runtime.task_publication as module
        with unittest.mock.patch.object(module, "read_plan", side_effect=OSError("archive gone")):
            self.assertFalse(TaskPublication._replan_criteria(service, turn, NEW))
