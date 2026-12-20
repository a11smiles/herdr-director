from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
TICKING = ("The developer implements these criteria and does not tick them. QA ticks a box only after independently "
           "validating that criterion; an unticked box means not validated.")
TASK = """### Outcome

As a user, I want the value kept, so that nothing is lost.

### Acceptance criteria

- [ ] 1. Given a value, when it is saved, then it is kept.
- [ ] 2. Given a bad value, when it is saved, then the error is shown.

%s

### Area

core

### Context

- Parent: #5
- Lane: Standard
""" % TICKING


def load(case):
    """new_issue.py with the scripts folder importable (and every module it imports forgotten) until the test ends."""
    for patcher in (patch.object(sys, "path", [str(SCRIPTS)] + sys.path), patch.dict(sys.modules)):
        patcher.start()
        case.addCleanup(patcher.stop)
    for name in ("set_status", "edit_issue", "state", "train_project", "board", "delivery_check", "criteria"):
        sys.modules.pop(name, None)
    return runpy.run_path(str(SCRIPTS / "new_issue.py"))


class NewIssueBodyTests(unittest.TestCase):
    def setUp(self):
        self.n = load(self)
        self.Refusal = self.n["Refusal"]

    def test_headings_inside_fences_and_comments_are_not_sections(self):
        sections = self.n["sections"]
        text = ("### One\na\n```\n### Hidden\n```\n### Two\n<!-- ### Gone\n-->\nb\n~~~\n### Tilde\n~~~\n"
                "`<!-- code span -->` still ### Two text\n### Three\n<!--> x\n<!---> y\n### Four\n\\<!-- escaped\n")
        self.assertEqual([heading for heading, _ in sections(text)], ["One", "Two", "Three", "Four"])
        self.assertIn("### Hidden", dict(sections(text))["One"])
        self.assertEqual(sections("no headings"), [])

    def test_comments_are_stripped_outside_code_spans_and_unclosed_ones_continue(self):
        strip, start = self.n["strip_comments"], self.n["comment_start"]
        self.assertEqual(strip("a <!-- b --> c", False), ("a  c", False))
        self.assertEqual(strip("a <!-- b", False), ("a ", True))
        self.assertEqual(strip("still --> done", True), (" done", False))
        self.assertEqual(strip("x <!--> y", False), ("x  y", False))
        self.assertEqual(strip("x <!---> y", False), ("x  y", False))
        self.assertEqual(strip("all inside", True), ("", True))
        self.assertEqual(start("`<!--` real <!--"), 12)
        self.assertEqual(start("``a ` <!-- ``"), -1)
        self.assertEqual(start("\\<!-- <!--"), 6)
        self.assertEqual(start("`unclosed <!--"), 10)
        self.assertEqual(self.n["advance"]("```py", None, False), (("`", 3), False))
        self.assertEqual(self.n["advance"]("```", ("`", 3), False), (None, False))
        self.assertEqual(self.n["advance"]("``", ("`", 3), False), (("`", 3), False))
        self.assertEqual(self.n["advance"]("```", None, True), (None, True))

    def test_paragraphs_group_non_blank_lines_and_templates_name_their_required_sections(self):
        self.assertEqual(self.n["paragraphs"]("a\n b \n\n\nc\n"), [["a", "b"], ["c"]])
        task = self.n["read_template"]("Task")
        self.assertEqual(task.required, ["Outcome", "Acceptance criteria", "Area", "Context"])
        self.assertTrue(task.fenced.startswith("### Outcome"))
        self.assertEqual(self.n["ticking_paragraph"](), TICKING)
        self.assertEqual(self.n["kinds"](), ("Feature", "Requirement", "Task", "Bug", "Question"))
        with patch.dict(self.n["kinds"].__globals__, TEMPLATES="/nonexistent"):
            self.assertEqual(self.n["kinds"](), ())

    def test_a_task_body_must_hold_the_template_sections_criteria_ticking_text_and_one_lane(self):
        check = self.n["check_body"]
        check("Task", TASK)
        def refused(body, expected, kind="Task"):
            with self.subTest(expected=expected), self.assertRaisesRegex(self.Refusal, expected):
                check(kind, body)
        refused(TASK.replace("### Area\n\ncore\n\n", ""), 'missing section "### Area"')
        refused(TASK.replace("### Outcome\n\nAs a user, I want the value kept, so that nothing is lost.\n", "### Outcome\n<!-- x -->\n<role>\n"),
                'section "### Outcome" is empty')
        refused(TASK.replace("### Area\n\ncore\n\n### Context", "### Context").replace("- Lane: Standard\n", "- Lane: Standard\n\n### Area\n\ncore\n"),
                'out of order')
        refused(TASK + "\n### Context\n\nagain\n", "appears more than once")
        refused(TASK.replace("- [ ] 2. Given a bad value, when it is saved, then the error is shown.", "- [ ] 3. nope"),
                'criterion 2 must be "- \\[ \\] 2. Given')
        refused(TASK.replace("- [ ] 1.", "- [x] 1."), "criterion 1 must be")
        refused(TASK.replace(TICKING, "Tick them."), "ticking paragraph")
        refused(TASK.replace("- Lane: Standard", "- Lane: Huge"), "exactly one Lane line")
        refused(TASK.replace("- Lane: Standard", "- Lane: Standard\n- Lane: High"), "exactly one Lane line")
        refused(TASK.replace("then it is kept", "then it is merged to the train"), "criterion 1 requires the commit merged to the train")

    def test_other_kinds_check_only_their_own_required_sections(self):
        check = self.n["check_body"]
        check("Feature", "### Outcome\n\nThe result.\n\n### Acceptance criteria\n\n- the thing\n")
        check("Feature", "### Outcome\n\nThe result.\n")
        check("Feature", "### Outcome\n\nThe result.\n\n### Scope\n\n- In: a\n- Out: b\n\n### Area\n\ncore\n")
        with self.assertRaisesRegex(self.Refusal, 'missing section "### Outcome"'):
            check("Feature", "### Scope\n\n- In: a\n")
        check("Bug", "### What happened\n\na\n\n### Steps to reproduce\n\nb\n\n### Expected behavior\n\nc\n\n### Actual behavior\n\nd\n")
        with self.assertRaisesRegex(self.Refusal, 'missing section "### Acceptance criteria"'):
            check("Requirement", "### Outcome\n\nThe result.\n")
        with self.assertRaisesRegex(self.Refusal, 'is empty'):
            check("Requirement", "### Outcome\n\n<The outcome <nested>>\n\n### Acceptance criteria\n\nx\n")
        only = self.n["only_placeholders"]
        self.assertEqual([only("<a> <b>"), only("<a"), only("a <b>"), only("> <"), only("text")], [True, False, False, False, False])
        self.assertTrue(self.n["is_empty"]("  \n<!-- c -->\n"))
        self.assertFalse(self.n["is_empty"]("a <T> inline"))

    def test_a_criterion_naming_the_train_merge_is_refused_only_in_its_outcome_part(self):
        requires, refusal = self.n["requires_train_merge"], self.n["train_merge_refusal"]
        self.assertTrue(requires("Given x, when y, then the commit is merged by the train"))
        self.assertTrue(requires("the TRAIN merges it"))
        self.assertFalse(requires("Given the train, when merged, then it is kept"))
        self.assertFalse(requires("then train only"))
        body = TASK.replace("- [ ] 2. Given a bad value, when it is saved, then the error is shown.",
                            "- [ ] 2. Given a bad value, when saved, then the\n  train merges it.")
        self.assertIn("criterion 2 requires", refusal("Task", body))
        self.assertIsNone(refusal("Requirement", body))
        self.assertIsNone(refusal("Task", TASK))
        self.assertEqual(list(self.n["task_criteria"]("### Other\n1. x\n### Acceptance criteria\n- [ ] 1. a\n  b\n\n2. c\n### Next\n3. d")),
                         [("1", "a b"), ("2", "c")])
