"""sibling_hierarchy: native issue identity, the project edit command, retained text and the transfer's readbacks."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import sibling_hierarchy as sh
from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused

URL = "https://api.github.com/repos/o/r/issues/"


def body(*items):
    return "### Outcome\n\nO\n\n### Acceptance criteria\n" + "".join(f"- [ ] {i}. {t}\n" for i, t in enumerate(items, 1))


class NativeIssueTests(unittest.TestCase):
    def read(self, rows, placement=dict(title="Iteration 5")):
        def query(args):
            return rows[args[1].rsplit("/issues/", 1)[1]]
        with patch.object(sh, "query", side_effect=query), patch.object(sh, "iteration_membership", return_value=placement):
            return sh.native_issue(dict(slug="o/r"), 5)

    def test_issue_identity_parent_and_iteration_are_read_from_the_same_repository(self):
        issue = dict(number=5, url=URL.upper() + "5", title="T", body="B", state="open", type=dict(name="Task"))
        found = self.read({"5": issue, "5/parent": dict(number=2, url=URL + "2")})
        self.assertEqual(found, dict(number=5, kind="Task", parent=2, title="T", body="B", state="open", iteration="Iteration 5"))
        self.assertIsNone(self.read({"5": dict(issue, type=None), "5/parent": dict(number=2, url=URL + "2")})["kind"])
        for name, rows, placement in (
                ("foreign issue", {"5": dict(issue, url="https://api.github.com/repos/x/y/issues/5"), "5/parent": dict(number=2, url=URL + "2")}, {}),
                ("bad number", {"5": dict(issue, number=0), "5/parent": dict(number=2, url=URL + "2")}, {}),
                ("foreign parent", {"5": issue, "5/parent": dict(number=2, url="https://example.com/2")}, {}),
                ("other number", {"5": dict(issue, number=6, url=URL + "6"), "5/parent": dict(number=2, url=URL + "2")}, {}),
                ("unplaced", {"5": issue, "5/parent": dict(number=2, url=URL + "2")}, None)):
            with self.subTest(name), self.assertRaisesRegex(Refused, "split"):
                self.read(rows, placement) if placement != {} else self.read(rows)


class ProjectEditTests(unittest.TestCase):
    def edit(self, verb, value, code=0):
        with tempfile.TemporaryDirectory() as folder:
            reply = subprocess.CompletedProcess([], code, b"", b"")
            with patch.object(sh, "registered_program", return_value="/bin/edit") as program, \
                    patch.object(sh.subprocess, "run", return_value=reply) as run:
                sh.project_edit(dict(root=folder), verb, 7, value)
            return program, run, Path(folder).resolve()

    def test_each_native_verb_passes_its_value_and_a_nonzero_exit_requires_readback(self):
        program, run, root = self.edit("scope", dict(after=dict(title="T")))
        self.assertEqual(program.call_args.args[1], "editIssue")
        self.assertEqual(run.call_args.args[0], ["/bin/edit", "scope", "7", "-"])
        self.assertEqual(run.call_args.kwargs["input"], canonical(dict(after=dict(title="T"))))
        self.assertEqual(run.call_args.kwargs["cwd"], root)
        self.assertEqual(self.edit("iteration", "Iteration 5")[1].call_args.args[0], ["/bin/edit", "iteration", "7", "Iteration 5"])
        self.assertEqual(self.edit("iteration", None)[1].call_args.args[0][3], "none")
        self.assertEqual(self.edit("sub-issue", 9)[1].call_args.kwargs["input"], b"")
        with self.assertRaisesRegex(Refused, r"native sub-issue operation on #7 requires readback \(exit 4\)"):
            self.edit("sub-issue", 9, code=4)


class RetainedTextTests(unittest.TestCase):
    RAW = ("### Outcome\n\nOld aggregate.\n\n### Acceptance criteria\n- [ ] 1. First.\n- [ ] 2. Second.\n- [ ] 3. Third.\n\n"
           "### Context\nOwner note.\n")

    def scope(self, kept=(1, 3), title="Only first and third"):
        texts = {1: "First.", 2: "Second.", 3: "Third."}
        return dict(originalCriteria=list(kept), title=title, body=body(*(texts[n] for n in kept)))

    def groups(self):
        return [dict(requirement=9, originalCriteria=[2], supports=[]),
                dict(requirement=10, originalCriteria=[], supports=[dict(task=5, criterion=1), dict(task=6, criterion=2)])]

    def test_the_retained_requirement_keeps_its_criteria_renumbers_them_and_cites_every_new_owner(self):
        text = sh.retained_text(self.RAW, self.scope(), self.groups(), "receipt-1")
        self.assertIn("- [ ] 2. Third.", text)
        self.assertNotIn("Second.", text.split("### Requirement split")[0])
        self.assertIn("### Outcome\n\nOnly first and third\n\n", text)
        self.assertIn("Owner note.", text)
        self.assertIn("<!-- process-split:receipt-1 -->", text)
        self.assertIn("- Original criteria 2: #9.", text)
        self.assertIn("- Supporting criteria Task #5 criterion 1, Task #6 criterion 2: #10.", text)
        crlf = sh.retained_text(self.RAW.replace("\n", "\r\n"), self.scope(), [], "r")
        self.assertIn("\r\n- [ ] 2. Third.\r\n", crlf)
        ledger = self.RAW + '<!-- criteria-ledger {"1": {"by": "qa", "evidence": "e", "hash": "h"}} -->\n'
        kept = sh.retained_text(ledger, self.scope(), [], "r")
        self.assertIn('"_numbers": [1, 2]', kept)

    def test_ambiguous_malformed_unreconciled_or_lossy_sources_are_refused(self):
        refused = (
            ("two sections", self.RAW + "### Acceptance criteria\n- [ ] 4. Extra.\n", self.scope(), "one well-formed"),
            ("malformed", self.RAW.replace("- [ ] 2. Second.", "* second"), self.scope(), "one well-formed"),
            ("ticked and moved", self.RAW.replace("- [ ] 3.", "- [x] 3."), self.scope(), "QA evidence requiring reconciliation"),
            ("ledger dropped", self.RAW + '<!-- criteria-ledger {"2": {"by": "qa"}} -->\n', self.scope(), "QA evidence"),
            ("two outcomes", "### Outcome\nA\n\n### Outcome\nB\n\n" + self.RAW.split("\n\n", 1)[1], self.scope(), "ambiguous Outcome"),
            ("lossy", self.RAW, dict(self.scope(), body=body("First.", "Different.")), "lost original written criteria"))
        for name, raw, scope, text in refused:
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                sh.retained_text(raw, scope, [], "r")
        added = sh.retained_text(self.RAW.split("### Outcome\n\nOld aggregate.\n\n")[1], self.scope(), [], "r")
        self.assertTrue(added.startswith("### Outcome\n\nOnly first and third\n\n"))


class ApplyTransferTests(unittest.TestCase):
    def setUp(self):
        before = dict(title="T2", body=body("A", "B"))
        self.after = dict(title="T2", body=body("A"))
        self.native = {
            2: dict(number=2, kind="Requirement", parent=1, iteration="cur", state="open", **before),
            9: dict(number=9, kind="Requirement", parent=1, iteration="next", state="open", title="T9", body=body("B")),
            3: dict(number=3, kind="Task", parent=2, iteration="cur", state="open", title="t3", body=body("A")),
            4: dict(number=4, kind="Task", parent=2, iteration="cur", state="open", title="t4", body=body("B"))}
        self.packet = dict(parent=2, feature=1, before=before, after=self.after,
            requirements={"2": dict(iteration="cur", criteria=["A"], title="T2"), "9": dict(iteration="next", criteria=["B"], title="T9")},
            tasks={"3": dict(target=2, iteration="cur", criteria=["A"], dependencies=[]),
                   "4": dict(target=9, iteration="cur", criteria=["B"], dependencies=[])})
        self.calls, self.applied, self.edges = [], True, []

    def size(self, _, n):
        members = [t for t, r in self.native.items() if r["kind"] == "Task" and r["parent"] == n]
        return dict(tasks=members, overLimit=False, otherIteration=[t for t in members if self.native[t]["iteration"] != self.native[n]["iteration"]])

    def write(self, _, verb, n, value):
        self.calls.append((verb, n))
        if not self.applied:
            return
        if verb == "scope":
            self.native[n].update(value["after"])
        elif verb == "iteration":
            self.native[n]["iteration"] = value
        else:
            self.native[value]["parent"] = n

    def apply(self):
        return sh.apply_transfer(self.packet, dict(slug="o/r"), "source", lambda _, n: deepcopy(self.native[n]), self.size,
                                 self.write, Mock(), lambda _, n: dict(relationships=self.edges))

    def test_each_missing_native_placement_is_written_once_in_order_and_confirmed_by_readback(self):
        self.apply()
        self.assertEqual(self.calls, [("iteration", 4), ("sub-issue", 9), ("scope", 2)])
        self.assertEqual((self.native[4]["parent"], self.native[4]["iteration"]), (9, "next"))
        self.apply()
        self.assertEqual(len(self.calls), 3)

    def test_unconfirmed_writes_and_outside_edits_stop_the_transfer_at_the_first_difference(self):
        self.applied = False
        for name, text in (("iteration", "iteration needs native readback"),):
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                self.apply()
        self.native[4]["iteration"] = "next"
        with self.assertRaisesRegex(Refused, "parent needs native readback"):
            self.apply()
        self.native[4]["parent"] = 9
        with self.assertRaisesRegex(Refused, "retained Requirement scope needs native readback"):
            self.apply()
        outside = (
            ("owner placement", lambda: self.native[9].update(iteration="elsewhere"), "changed its native parent or placement"),
            ("owner parent", lambda: self.native[9].update(parent=8), "changed its native parent or placement"),
            ("original edited", lambda: self.native[2].update(title="Edited"), "edited outside the split"),
            ("sibling scope", lambda: self.native[9].update(title="Renamed"), "changed its delivery scope"),
            ("task criteria", lambda: self.native[3].update(body=body("Z")), "changed outside its signed transfer"),
            ("task placement", lambda: self.native[3].update(iteration="elsewhere"), "changed outside its signed transfer"),
            ("task edges", lambda: self.edges.append(dict(repository="o/r", number=1, type="blocked_by", rule="x")), "native prerequisites"),
            ("extra task", lambda: self.native.update({8: dict(self.native[3], number=8)}), "gained or lost a direct Task"))
        for name, change, text in outside:
            self.setUp()
            self.applied = True
            change()
            with self.subTest(name), self.assertRaisesRegex(Refused, text):
                self.apply()
        self.setUp()
        self.native[3]["parent"] = 9
        self.native[3]["iteration"] = "next"
        self.packet["tasks"]["3"] = dict(target=2, iteration="cur", criteria=["A"], dependencies=[])
        with self.assertRaisesRegex(Refused, "changed outside its signed transfer"):
            self.apply()
