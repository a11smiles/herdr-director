from pathlib import Path
import tempfile
import unittest

from kit.runtime.plans import extract_scope, read_plan, review_index, save_plan, Refused


class PlanTests(unittest.TestCase):
    def test_short_operation_reference_locates_the_authored_command_under_the_shared_heading(self):
        criterion = "Write ochre followed by one newline."
        command = r"printf 'ochre\n' | cmp - palette.txt"
        plan = "\n".join(["# Plan", "## Shared operations", "### OP-1: Compare exact bytes", command,
                          "### OP-10: Other check", "echo unrelated", "## Criterion 1", "> " + criterion,
                          "Use OP-1 on the amended file.", "## Scope", "- `palette.txt`"])
        index = review_index(plan, [criterion])
        self.assertEqual(index["criteria"][0]["definitions"], ["OP-1: Compare exact bytes"])
        definition = next(d for d in index["definitions"] if d["title"].startswith("OP-1:"))
        self.assertEqual(plan.splitlines()[definition["start"]:definition["end"]], [command])

    def test_review_index_locates_shared_acceptance_checks_without_reprinting_the_inventory(self):
        criteria=["Resolve links at the installed location.","Refuse missing targets."]
        sections=["## Criterion "+str(i)+"\n> "+c+"\nAction: resolve each maintained link.\n"
                  "Prerequisite: the pinned checkout is installed.\nCheck: [Coverage](#inventory-coverage)."
                  for i,c in enumerate(criteria,1)]
        paths=[f"docs/ref-{n}.md" for n in range(200)]
        plan="\n".join(sections+["## Inventory coverage","Compare generated paths with every pinned source in both directions.",
                                 "## Scope",*["- `"+p+"`" for p in paths]])
        index=review_index(plan,criteria)
        self.assertEqual(index["scope"]["pathCount"],200)
        self.assertEqual([r["definitions"] for r in index["criteria"]],[["Inventory coverage"]]*2)
        self.assertEqual([r["criterion"] for r in index["criteria"]],criteria)
        lines=plan.splitlines()
        for row in index["criteria"]:
            work=lines[row["firstLine"]-1:row["lastLine"]]
            self.assertTrue(any(s.startswith("Prerequisite:") for s in work))
            self.assertTrue(any(s.startswith("Check:") for s in work))
        self.assertNotIn(paths[-1],str(index))
        with self.assertRaisesRegex(Refused,"scope"):
            review_index(plan.replace("- `docs/ref-1.md`","- ../outside"),criteria)

    def setUp(self):
        self.plan = "## Criterion 1\n> First result\nRun the test.\n## Scope\n- `web/component.ts`\n"

    def test_registered_plan_round_trips_by_digest_and_tampering_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            digest, paths = save_plan(tmp,self.plan,["First result"])
            self.assertEqual(paths,["web/component.ts"])
            self.assertEqual(read_plan(tmp,digest).decode(),self.plan)
            (Path(tmp)/digest).write_text("replacement")
            with self.assertRaisesRegex(Refused,"differs"):
                read_plan(tmp,digest)

    def test_requires_quoted_criteria_concrete_steps_and_repository_paths(self):
        for bad in (self.plan.replace("First result","Second result"),self.plan.replace("Run the test.",""),
                    self.plan.replace("web/component.ts","../other"),self.plan.replace("## Scope","## Other")):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                extract_scope(bad,["First result"])
