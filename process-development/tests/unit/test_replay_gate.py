"""The replay gate compares two kits over a recorded state: its verdict, and that nothing under replay reaches outward."""
import contextlib
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import kit.runtime
from test_held_receipt_route import synthetic

SCRIPT = Path(__file__).resolve().parents[2] / "replay-gate.py"
KIT = Path(kit.runtime.__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("replay_gate", SCRIPT)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def row(stage="qa", place="seated", who="lead", step=None, errors=()):
    return dict(stage=stage, place=place, who=who, reason="r", step=step, errors=list(errors))


def verdict(base, cand):
    return gate.judge(base, cand)


def record(folder):
    """A synthetic project: Task #123 at conformance, Task #456 waiting for its owner, Task #789 already finished."""
    _, state = synthetic("conformance", dict(conformance="none", qa="none", completion="none"), False, False)
    state["tasks"]["456"] = dict(stage="owner-decision", ownerDecision=dict(reason="asks the owner", at=900))
    state["tasks"]["789"] = dict(stage="complete")
    path = Path(folder) / "record.json"
    path.write_text(json.dumps(dict(revision="0" * 40, state=state)))
    return str(path)


def changed(folder, name, code):
    """A copy of the kit whose foresee module has `code` appended, as a candidate under test."""
    copy = Path(folder) / name
    shutil.copytree(KIT, copy, ignore=shutil.ignore_patterns("__pycache__"))
    with open(copy / "runtime" / "foresee.py", "a") as handle:
        handle.write("\n" + code + "\n")
    return str(copy)


def gated(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gate.main(list(args))
    return code, out.getvalue()


class VerdictTests(unittest.TestCase):
    def test_each_kind_of_regression_is_named_and_an_improvement_never_fails(self):
        refused = dict(stage="qa", refused="this head and plan already have a review receipt")
        self.assertEqual(verdict(row(), row(place="parked"))[0], ["seated -> parked"])
        self.assertEqual(verdict(row(place="held"), row(place="held"))[0], [])
        self.assertEqual(verdict(row(), row(who="owner"))[0], ["who becomes owner"])
        self.assertIn("earlier stage", verdict(row("qa"), row("plan"))[0][0])
        self.assertIn("step disagreement", verdict(row(), row(step=refused))[0][0])
        self.assertEqual(verdict(row(), None)[0], ["missing from the candidate"])
        self.assertIn("raised: boom", verdict(row(), row(errors=["boom"]))[0][0])
        bad, good = verdict(row(place="parked", who="owner", step=None), row("qa", "unseated", "process"))
        self.assertEqual(bad, [])
        self.assertEqual(len(good), 2)

    def test_the_report_lists_each_differing_task_before_and_after_and_counts_regressions(self):
        base = dict(kit="old", before={"123": row()}, after={"123": row()}, reexamined={}, would=[])
        cand = dict(kit="new", before={"123": row()}, after={"123": row(place="parked")}, reexamined={"123": "moved"},
                    would=["would call gh api x"])
        found = gate.compare(base, cand)
        lines, failures = gate.report(base, cand, found)
        self.assertEqual((failures, list(found)), (1, ["after"]))
        text = "\n".join(lines)
        self.assertIn("#123 [REGRESSION] seated -> parked", text)
        self.assertIn("would call gh api x", text)
        self.assertTrue(text.endswith("FAIL: 1 regression(s)"))
        self.assertEqual(gate.compare(base, base), {})


class ReplayTests(unittest.TestCase):
    def test_the_same_kit_on_both_sides_passes_and_reads_every_open_task(self):
        with tempfile.TemporaryDirectory() as folder:
            code, text = gated("--record", record(folder), "--baseline", str(KIT), "--candidate", str(KIT), "--json")
            result = json.loads(text)
            self.assertEqual((code, result["passed"], result["differing"]), (0, True, {}))
            self.assertEqual(sorted(result["candidate"]["before"]), ["123", "456"])
            self.assertEqual(result["candidate"]["before"]["456"]["place"], "parked")
            self.assertEqual(result["candidate"]["before"]["123"]["step"]["stage"], "conformance")

    def test_a_candidate_that_parks_a_task_fails_and_what_it_tries_outward_is_blocked_and_named(self):
        with tempfile.TemporaryDirectory() as folder:
            parks = changed(folder, "parks", "import subprocess\n"
                            "def standing(state, issue, now, seated):\n"
                            "    subprocess.run(['gh', 'api', 'repos/o/r/issues/123'])\n"
                            "    try:\n        open('/nonexistent-replay/x', 'w')\n    except OSError:\n        pass\n"
                            "    return 'parked', 'planted'")
            code, text = gated("--record", record(folder), "--baseline", str(KIT), "--candidate", parks)
            self.assertEqual(code, 1)
            self.assertIn("#123 [REGRESSION] unseated -> parked; who becomes owner", text)
            self.assertIn("candidate kit tried (blocked): would call gh api repos/o/r/issues/123; would write /nonexistent-replay/x", text)
            self.assertFalse(Path("/nonexistent-replay").exists())

    def test_a_candidate_whose_under_work_raises_fails_with_the_task_and_the_error(self):
        with tempfile.TemporaryDirectory() as folder:
            raises = changed(folder, "raises", "def waiting(state, now):\n    raise KeyError('planted')")
            code, text = gated("--record", record(folder), "--baseline", str(KIT), "--candidate", raises)
            self.assertEqual(code, 1)
            self.assertIn("raised: under-work: KeyError", text)
            self.assertIn("KeyError: 'planted'", text)


if __name__ == "__main__":
    unittest.main()
