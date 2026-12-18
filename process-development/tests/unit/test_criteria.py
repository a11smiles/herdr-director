import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

BODY = """Intro

### Acceptance criteria
- [ ] 1. The CLI exits 0 when input is valid
- [ ] 2. The CLI exits 2 when input is invalid

### Notes
- [ ] 3. not a criterion here
"""
HEAD = "a" * 40


class CriteriaBase(unittest.TestCase):
    def setUp(self):
        scripts = Path(settings.__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.c = runpy.run_path(str(scripts / "criteria.py"))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for p in (patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules)):
            p.start()
            self.addCleanup(p.stop)

    def ticked(self, body=BODY, numbers=(1, 2)):
        for n in numbers:
            body = self.c["tick"](body, n, "qa-analyst", "tests pass")
        return body


class CriteriaPureTests(CriteriaBase):
    def test_parse_malformed_and_text_helpers(self):
        c = self.c
        self.assertEqual([(x["number"], x["ticked"]) for x in c["parse"](BODY)], [(1, False), (2, False)])
        self.assertEqual(c["parse"](None), [])
        odd = BODY.replace("- [ ] 2.", "* [ ] 2.").replace("- [ ] 1.", "- [X] 1.")
        self.assertEqual(c["malformed"](odd), ["* [ ] 2. The CLI exits 2 when input is invalid"])
        self.assertTrue(c["parse"](odd)[0]["ticked"])
        self.assertEqual(c["text_hash"]("a  b\n c"), c["text_hash"]("a b c"))
        self.assertNotEqual(c["text_hash"]("a"), c["text_hash"]("b"))
        self.assertEqual(c["shown"]("ok\x1b[31m"), "ok\\x1b[31m")
        self.assertEqual((c["newline"]("a\r\nb"), c["newline"]("a\nb"), c["newline"](None)), ("\r\n", "\n", "\n"))

    def test_debt_items_refusal_rules(self):
        def item(title, text="Then the log lists #7 once"):
            return {"title": title, "body": "### Acceptance criteria\n- [ ] 1. " + text}
        refuse = self.c["debt_items_refusal"]
        ok = {"requirement": item("Req", "Then the report cites #7"), "tasks": [item("T1")]}
        self.assertIsNone(refuse(ok, 7))
        self.assertIsNone(refuse({**ok, "tasks": [item("T1"), {**item("T2"), "after": [1]}]}, 7))
        cases = [
            ({**ok, "tasks": [{**item("T1"), "after": [1]}]}, "distinct earlier Tasks"),
            ({**ok, "tasks": [item("T1"), {**item("T2"), "after": [1, 1]}]}, "distinct earlier Tasks"),
            ({**ok, "requirement": {**ok["requirement"], "after": []}}, "distinct earlier Tasks"),
            ({**ok, "tasks": []}, "one to ten direct Tasks"),
            ({**ok, "tasks": [item("T%d" % n) for n in range(11)]}, "one to ten direct Tasks"),
            ({**ok, "tasks": [item("Req")]}, "distinct title"),
            ({**ok, "tasks": [{"title": "T", "body": "b", "extra": 1}]}, "distinct title"),
            ({**ok, "tasks": [{"title": "T", "body": " "}]}, "distinct title"),
            ({**ok, "tasks": [item("a\nb")]}, "distinct title"),
            ({**ok, "tasks": [{"title": "T", "body": "no criteria"}]}, "one unchecked observable criterion"),
            ({**ok, "tasks": [{"title": "T", "body": "### Acceptance criteria\n- [x] 1. done"}]}, "one unchecked"),
            ({**ok, "tasks": [item("T", "Then a and b")]}, "split compounded"),
            ({**ok, "tasks": [item("Fix and add")]}, "split compounded"),
            ({"requirement": item("Req", "Then no citation"), "tasks": [item("T")]}, "cite the source Task"),
        ]
        for spec, message in cases:
            with self.subTest(message=message):
                self.assertIn(message, refuse(spec, 7))

    def test_ledger_roundtrip_and_tolerant_reading(self):
        c = self.c
        body = c["with_ledger"]("text\r\n\r\n", {"1": {"by": "qa-analyst"}}, [2, 1])
        self.assertTrue(body.endswith("\r\n"))
        self.assertEqual(c["ledger"](body), {"1": {"by": "qa-analyst"}})
        self.assertEqual(c["recorded_numbers"](body), [1, 2])
        self.assertEqual(c["with_ledger"](body, {}), "text\r\n")  # replaced and dropped; no numbers kept
        for bad in ("<!-- criteria-ledger {nope} -->", "<!-- criteria-ledger [1] -->", "x", None):
            self.assertEqual(c["raw_ledger"](bad), {})
        deep = "<!-- criteria-ledger " + "[" * 100000 + " -->"
        self.assertEqual(c["raw_ledger"](deep), {})
        self.assertEqual(c["recorded_numbers"]('<!-- criteria-ledger {"_numbers": [1, "x", 2.0, 3]} -->'), [1, 3])
        self.assertEqual(c["recorded_numbers"]('<!-- criteria-ledger {"_numbers": 5} -->'), [])

    def test_problems_names_every_way_a_box_is_not_validated(self):
        c = self.c
        self.assertIn("no checkbox criteria", c["problems"]("nothing")[0])
        self.assertEqual(len(c["problems"](BODY)), 2)
        self.assertEqual(c["problems"](self.ticked()), [])
        hand = BODY.replace("- [ ] 1.", "- [x] 1.")
        self.assertIn("ticked but QA didn't record it", c["problems"](hand)[0])
        ledger = c["with_ledger"](hand, {"1": {"by": "dev", "hash": "x"}})
        self.assertIn("ticked by dev, not QA", c["problems"](ledger)[0])
        edited = self.ticked().replace("exits 0", "exits 9")
        self.assertIn("criterion 1 changed after QA ticked it", c["problems"](edited)[0])
        removed = self.ticked().replace("- [x] 2. The CLI exits 2 when input is invalid\n", "")
        self.assertIn("criterion 2 is missing", c["problems"](removed)[0])
        mangled = BODY.replace("- [ ] 2.", "* [ ] 2.")
        self.assertTrue(any("isn't a well-formed criterion" in p for p in c["problems"](mangled)))

    def test_tick_untick_refresh_and_edit_problems_enforce_qa_only(self):
        c = self.c
        for fn, args in ((c["tick"], (BODY, 1, "dev", "e")), (c["untick"], (BODY, 1, "dev")),
                         (c["tick"], (BODY, 1, "qa-analyst", "  ")), (c["tick"], (BODY, 9, "qa-analyst", "e")),
                         (c["untick"], (BODY, 9, "qa-analyst"))):
            with self.subTest(fn=fn.__name__, args=args[1:]), self.assertRaises(c["Refusal"]):
                fn(*args)
        done = self.ticked()
        self.assertIn("- [x] 1.", done)
        self.assertNotIn("- [x] 1.", c["untick"](done, 1, "qa-analyst"))
        self.assertEqual(c["refresh"](done), (done, []))
        stale = done.replace("exits 0", "exits 9")
        fresh, flagged = c["refresh"](stale)
        self.assertEqual(flagged, ["criterion 1 changed after QA ticked it; QA must validate it again"])
        self.assertIn("- [ ] 1.", fresh)
        self.assertEqual(c["ledger"](fresh).keys(), {"2"})
        gone, flagged = c["refresh"](done.replace("- [x] 2. The CLI exits 2 when input is invalid\n", ""))
        self.assertEqual(flagged, ["criterion 2 was removed; QA must confirm the task's criteria again"])
        self.assertEqual(c["recorded_numbers"](gone), [1])
        self.assertEqual(c["edit_problems"](BODY, done, "qa-analyst"), [])
        self.assertIn("dev changed the box of criterion 1", c["edit_problems"](BODY, done, "dev")[0])
        self.assertIn("ticked without a QA record", c["edit_problems"](BODY, BODY.replace("- [ ] 1.", "- [x] 1."), "qa-analyst")[0])
        self.assertEqual(c["edit_problems"](BODY, BODY, "dev"), [])


class CriteriaGhTests(CriteriaBase):
    def setUp(self):
        super().setUp()
        proj = self.root / "proj"
        (proj / ".process").mkdir(parents=True)
        (proj / ".process" / "project.json").write_text(json.dumps({"repository": {"slug": "o/r"}}))
        p = patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(proj)})
        p.start()
        self.addCleanup(p.stop)
        self.body, self.calls, self.edits, self.failure = BODY, [], [], None
        self.race = None

        def fake(argv, **kw):
            self.calls.append(argv)
            if self.failure:
                return subprocess.CompletedProcess(argv, self.failure[0], "", self.failure[1])
            if argv[1] == "api":
                return subprocess.CompletedProcess(argv, 0, json.dumps({"body": self.body}), "")
            if argv[1] == "issue" and argv[2] == "edit":
                self.body = Path(argv[argv.index("--body-file") + 1]).read_text()
                self.edits.append(self.body)
            return subprocess.CompletedProcess(argv, 0, "", "")
        p = patch.object(subprocess, "run", fake)
        p.start()
        self.addCleanup(p.stop)

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.c["main"](list(args))
        return code, err.getvalue()

    def test_gh_helpers_read_write_and_surface_failures(self):
        c = self.c
        self.assertEqual(c["read_slug"](), "o/r")
        self.assertEqual(c["issue_body"](5), BODY)
        self.assertEqual(self.calls[-1], ["gh", "api", "repos/o/r/issues/5"])
        c["write_body"](5, "new\n", BODY)
        self.assertEqual(self.edits, ["new\n"])
        with self.assertRaisesRegex(c["Refusal"], "changed while this update was made"):
            c["write_body"](5, "x", "stale")
        c["flag_issue"](5, ["a", "b"])
        self.assertEqual(self.calls[-1][-1], "QA re-validation needed (criteria refresh): a; b.")
        self.failure = (1, " nope \n")
        with self.assertRaisesRegex(RuntimeError, r"gh api x failed \(exit 1\): nope"):
            c["gh"]("api", "x")
        with patch.object(subprocess, "run", side_effect=OSError("missing")), self.assertRaisesRegex(RuntimeError, "can't run gh"):
            c["gh"]("api")
        self.assertEqual(self.c["option"](["--by", "x"], "--by"), "x")
        self.assertIsNone(self.c["option"](["--by"], "--by"))

    def test_main_check_tick_untick_refresh_and_usage(self):
        self.assertEqual(self.main("check", "5")[0], 2)
        code, err = self.main("tick", "5", "1", "--by", "qa-analyst", "--evidence", "proof")
        self.assertEqual(code, 0)
        self.assertIn("- [x] 1.", self.body)
        code, err = self.main("tick", "5", "2", "--by", "dev", "--evidence", "proof")
        self.assertEqual((code, "refused: dev may not tick" in err), (2, True))
        self.main("tick", "5", "2", "--by", "qa-analyst", "--evidence", "proof")
        code, err = self.main("check", "5")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.main("untick", "5", "2", "--by", "qa-analyst")[0], 0)
        self.assertIn("- [ ] 2.", self.body)
        self.body = self.body.replace("exits 0", "exits 9")
        code, err = self.main("refresh", "5")
        self.assertEqual(code, 0)
        self.assertIn("criterion 1 changed after QA ticked it", err)
        self.assertIn("QA re-validation needed", self.calls[-1][-1])
        self.calls.clear()
        self.assertEqual(self.main("refresh", "5")[0], 0)
        self.assertFalse(any(c[1] == "issue" for c in self.calls))
        for argv in ([], ["bogus"], ["check", "x"], ["check", "5", "6"], ["tick", "5", "1"], ["untick", "5", "1"]):
            with self.subTest(argv=argv):
                code, err = self.main(*argv)
                self.assertEqual((code, err.startswith("usage: criteria.py")), (1, True))
        self.failure = (4, "auth")
        code, err = self.main("check", "5")
        self.assertEqual((code, "criteria: gh api repos/o/r/issues/5 failed" in err), (3, True))

    def test_main_apply_qa_validates_the_report_and_edit_check_diffs_files(self):
        def report(**kw):
            r = {"issue": 5, "head": HEAD, "criteria": [{"criterion": "The CLI exits 0 when input is valid", "evidence": "t1"},
                                                         {"criterion": "The CLI exits 2 when input is invalid", "evidence": "t2"}]}
            r.update(kw)
            path = self.root / ("r%d.json" % len(list(self.root.glob("r*.json"))))
            path.write_text(json.dumps(r))
            return str(path)
        code, err = self.main("apply-qa", "5", report(), "--by", "qa-analyst")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.c["problems"](self.body), [])
        self.assertIn(HEAD + " t1", self.body)
        self.edits.clear()
        self.assertEqual(self.main("apply-qa", "5", report(), "--by", "qa-analyst")[0], 0)
        self.assertEqual(self.edits, [])  # an unchanged ledger is not rewritten
        self.body = BODY
        bad = [
            (report(), ["--by", "dev"], "refused"),
            (report(issue=6), ["--by", "qa-analyst"], "QA report must identify"),
            (report(head="zz"), ["--by", "qa-analyst"], "QA report must identify"),
            (report(criteria="x"), ["--by", "qa-analyst"], "QA report must identify"),
            (report(criteria=[3]), ["--by", "qa-analyst"], "entries must contain"),
            (report(criteria=[{"criterion": "other", "evidence": "e"}]), ["--by", "qa-analyst"], "differ from the QA report"),
            (report(criteria=[{"criterion": "The CLI exits 0 when input is valid", "evidence": " "},
                              {"criterion": "The CLI exits 2 when input is invalid", "evidence": "e"}]), ["--by", "qa-analyst"], "evidence missing"),
        ]
        for path, tail, message in bad:
            with self.subTest(message=message):
                code, err = self.main("apply-qa", "5", path, *tail)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        old, new = self.root / "old.md", self.root / "new.md"
        old.write_text(BODY)
        new.write_text(self.ticked())
        self.assertEqual(self.main("edit-check", str(old), str(new), "--by", "qa-analyst"), (0, ""))
        code, err = self.main("edit-check", str(old), str(new), "--by", "dev")
        self.assertEqual((code, "criteria: refused: dev changed the box of criterion 1" in err), (2, True))
        self.assertEqual(self.main("edit-check", str(old), str(self.root / "gone"), "--by", "dev")[0], 3)
