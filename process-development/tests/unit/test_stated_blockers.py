"""A blocker a Task's description states and the tracker lacks is recorded by the process, and the Task does not start ahead of it."""
import io
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import blockers
from kit.runtime.blockers import judge_stated_blockers, record_stated_blockers, stated_blockers, unrecorded_blockers
from kit.runtime.dispatch import Refused, new_state
from kit.runtime.scope_intake import _select_next, passed_over
from test_effects import MemoryStore

BINDING = dict(slug="o/r")
CONTEXT_818 = "- Parent: #134\n- Stream: website\n- Blocked by: #345, #346, #347\n"


def edge(number):
    return dict(number=number, repository="o/r", state="open", type="Task", rule="same-parent-peer")


class StatedBlockerTests(unittest.TestCase):
    def setUp(self):
        self.recorded = {818: [], 345: [], 346: [edge(346 + 1000)], 347: []}
        self.written, self.out = [], io.StringIO()
        self.context = dict(tasks=[dict(number=818, state="open", decisionContext=[CONTEXT_818], dependencies=[])])

    def report(self, binding, number):
        return dict(repository="o/r", issue=number, relationships=self.recorded.get(number, []))

    def read(self, args):
        number = int(args[1].rsplit("/", 1)[1])
        return dict(number=number, state="open") if number != 999 else {}

    def edit(self, binding, verb, number, blocker):
        self.written.append((verb, number, blocker))
        self.recorded[number] = self.recorded[number] + [edge(blocker)]

    def record(self):
        return record_stated_blockers(BINDING, self.context, report=self.report, read=self.read, edit=self.edit, out=self.out)

    def test_the_blocked_by_line_is_read_and_the_dependencies_it_names_are_recorded_and_read_back_by_the_process(self):
        self.assertEqual(stated_blockers(CONTEXT_818), [345, 346, 347])
        self.assertEqual((stated_blockers("- Blocked by: none"), stated_blockers("no line #9")), ([], []))
        self.assertEqual(self.record(), [(818, 345), (818, 346), (818, 347)])
        self.assertEqual(self.written, [("blocked-by", 818, n) for n in (345, 346, 347)])
        self.assertIn("recorded its stated dependency on #345", self.out.getvalue())
        self.context["tasks"][0]["dependencies"] = self.recorded[818]
        self.assertEqual(self.record(), [])

    def test_a_blocker_that_is_no_issue_or_would_make_a_cycle_or_is_refused_is_said_once_and_left_as_the_finding(self):
        self.context["tasks"][0]["decisionContext"] = ["- Blocked by: #999, #345, #346, #347"]
        self.recorded[345] = [edge(818)]  # #345 already waits for #818: recording would close a cycle
        def refusing(binding, verb, number, blocker):
            if blocker == 346:
                raise Refused("issue editor refused blocked-by #818 #346: boundary")
            self.edit(binding, verb, number, blocker)
        for _ in range(2):
            written = record_stated_blockers(BINDING, self.context, report=self.report, read=self.read, edit=refusing, out=self.out)
        self.assertEqual(written, [(818, 347)])
        said = self.out.getvalue()
        for part in ("names #999 as a blocker, which is no issue", "#345 is already blocked by it", "dependency on #346 was not recorded"):
            self.assertEqual(said.count(part), 1)

    def test_a_task_whose_description_names_an_unrecorded_open_blocker_is_held_until_it_is_recorded(self):
        self.assertEqual(unrecorded_blockers(BINDING, 818, CONTEXT_818, report=self.report, read=self.read), [345, 346, 347])
        self.recorded[818] = [edge(345), edge(346), edge(347)]
        self.assertEqual(unrecorded_blockers(BINDING, 818, CONTEXT_818, report=self.report, read=self.read), [])
        self.recorded[818] = []
        store = MemoryStore()
        state = new_state("r")
        state.update(epoch=1, owner=dict(machine="host", terminal="t1"), scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        store.state.update(state)
        def observe(binding, row):
            return dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0), body=CONTEXT_818), ["One result"]
        binding = dict(slug="r")
        with tempfile.TemporaryDirectory() as root, patch("sys.stderr", io.StringIO()):
            binding["root"] = root
            result = _select_next(dict(machine="host", witness=root + "/head"), store, binding,
                                       dict(issues=[dict(issue=818, parent=9, status="Todo")], iteration="week"), [], 1, lambda: True,
                                       observe=observe, ready=lambda *_: True, coverage=lambda issue: dict(ready=True),
                                       blockers=lambda *_: [], stated=lambda b, issue, body: dict(recorded=[], waits=[345, 346, 347]))
        self.assertNotEqual((result or {}).get("issue"), 818)
        self.assertEqual(passed_over(binding)[818], "waits for Task #345, Task #346, Task #347 named in its description")

    def test_selection_records_the_stated_dependencies_at_once_and_judges_by_the_description_when_it_cannot(self):
        blockers.TRIED.clear()
        blockers.SAID.clear()
        judge = lambda body=CONTEXT_818, edit=None: judge_stated_blockers(BINDING, 818, body, report=self.report, read=self.read,
                                                                          edit=edit or self.edit, out=self.out)
        self.assertEqual(judge(), dict(recorded=[345, 346, 347], waits=[]))
        self.assertEqual(self.written, [("blocked-by", 818, n) for n in (345, 346, 347)])
        self.assertEqual(judge(), dict(recorded=[], waits=[]))  # recorded: judged on the tracker's dependencies from now on
        # refused: tried once for this body revision, said once, and the Task waits for the open blockers its description names
        self.recorded[818] = []
        self.written.clear()
        def refuse(binding, verb, number, blocker):
            raise Refused("issue editor refused blocked-by: boundary")
        body = "- Blocked by: #345, #346"
        self.assertEqual(judge(body, refuse), dict(recorded=[], waits=[345, 346]))
        self.assertEqual(judge(body), dict(recorded=[], waits=[345, 346]))
        self.assertEqual(self.written, [])
        self.assertEqual(self.out.getvalue().count("dependency on #345 was not recorded"), 1)
        self.assertIn("Task #818 waits for Task #345 named in its description", self.out.getvalue())
        # a named blocker that is closed or no issue holds nothing: the Task starts
        closed = lambda args: dict(number=int(args[1].rsplit("/", 1)[1]), state="closed")
        self.assertEqual(judge_stated_blockers(BINDING, 818, "- Blocked by: #345, #999", report=self.report, read=closed, edit=self.edit,
                                               out=self.out), dict(recorded=[], waits=[]))

    def test_the_issue_editor_accepts_a_task_blocker_under_the_same_requirement_and_refuses_one_under_another(self):
        from pathlib import Path
        import runpy
        root = Path(__file__).resolve().parents[2]
        kit = root / "kit" if (root / "kit").is_dir() else root.parent / ".process"
        writer = runpy.run_path(str(kit / "scripts/new_issue.py"))
        parent, task = writer["Parent"], writer["Parent"]
        requirement = parent(134, "Requirement", "MVP1", 24)
        same = task(345, "Task", "MVP1", 134)
        other = task(900, "Task", "MVP1", 135)
        parents = {134: requirement, 135: parent(135, "Requirement", "MVP1", 24)}
        self.assertEqual(writer["boundary"]("Task", requirement, [same], parents, 818), ([345], [], None))
        refusal = writer["boundary"]("Task", requirement, [other], parents, 818)[2]
        self.assertIn("a Task is blocked only by a Task under the same Requirement (#134): remove --blocked-by 900", refusal)


if __name__ == "__main__":
    unittest.main()
