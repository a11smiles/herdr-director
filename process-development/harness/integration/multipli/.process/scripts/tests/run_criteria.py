"""Tests for ../criteria.py (#2316): acceptance criteria are `- [ ]` checkboxes that only QA ticks, and Complete is
refused while any is unticked. Each test is one behavior, named for it. The CLI tests run criteria.py with a fake `gh`
(a folder of their own) that serves one issue's body and records `gh issue edit`.

Usage: python3 -I -B run_criteria.py
"""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

here =os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
SCRIPT = os.path.join(here, "..", "criteria.py")
spec = importlib.util.spec_from_file_location("criteria", SCRIPT)
criteria = importlib.util.module_from_spec(spec)
spec.loader.exec_module(criteria)

BODY = """### Outcome

As the product owner, I want a thing.

### Acceptance criteria

- [ ] 1. Given a, when b, then c.
- [ ] 2. Given d, when e, then f.

The developer implements these criteria and does not tick them.

### Area

tooling
"""


def tick_all(body):
    for number in (1, 2):
        body = criteria.tick(body, number, "qa-analyst", "run_x.py: 3 tests, OK")
    return body


class Parsing(unittest.TestCase):
    def test_each_checkbox_criterion_is_read_with_its_number_text_and_state(self):
        found = criteria.parse(BODY)
        self.assertEqual([(1, "Given a, when b, then c.", False), (2, "Given d, when e, then f.", False)],
                         [(c["number"], c["text"], c["ticked"]) for c in found])

    def test_a_ticked_box_is_read_as_ticked(self):
        found = criteria.parse(BODY.replace("- [ ] 2.", "- [x] 2."))
        self.assertEqual([False, True], [c["ticked"] for c in found])

    def test_a_numbered_list_without_boxes_has_no_criteria(self):
        legacy = BODY.replace("- [ ] 1.", "1.").replace("- [ ] 2.", "2.")
        self.assertEqual([], criteria.parse(legacy))


class WhatHoldsComplete(unittest.TestCase):
    def test_an_unticked_criterion_is_named(self):
        found = criteria.problems(BODY)
        self.assertEqual(2, len(found), found)
        self.assertIn("criterion 1", found[0])
        self.assertIn("criterion 2", found[1])

    def test_every_criterion_ticked_by_qa_has_no_problem(self):
        self.assertEqual([], criteria.problems(tick_all(BODY)))

    def test_a_body_with_no_checkbox_criteria_is_refused_naming_the_absence(self):
        found = criteria.problems("### Outcome\n\nNothing here.\n")
        self.assertEqual(1, len(found), found)
        self.assertIn("no checkbox criteria", found[0])

    def test_a_tick_typed_into_the_body_without_qa_recording_it_is_refused_naming_the_rule(self):
        found = criteria.problems(BODY.replace("- [ ] 1.", "- [x] 1.").replace("- [ ] 2.", "- [x] 2."))
        self.assertEqual(2, len(found), found)
        self.assertIn("criterion 1 is ticked but QA didn't record it", found[0])

    def test_a_tick_recorded_by_another_role_is_flagged_naming_who_ticked(self):
        body = tick_all(BODY)
        entries = criteria.ledger(body)
        self.assertEqual({"1", "2"}, set(entries))
        self.assertEqual("qa-analyst", entries["1"]["by"])
        forged = body.replace('"by": "qa-analyst"', '"by": "typescript-developer"', 1)
        found = criteria.problems(forged)
        self.assertEqual(1, len(found), found)
        self.assertIn("typescript-developer", found[0])

    def test_a_criterion_whose_text_changed_after_qa_ticked_it_is_flagged(self):
        body = tick_all(BODY).replace("then c.", "then c and z.")
        found = criteria.problems(body)
        self.assertEqual(1, len(found), found)
        self.assertIn("criterion 1 changed after QA ticked it", found[0])

    def test_a_box_unticked_by_hand_with_its_ledger_entry_left_counts_as_unvalidated(self):
        found = criteria.problems(tick_all(BODY).replace("- [x] 1.", "- [ ] 1."))
        self.assertEqual(["criterion 1 isn't ticked: QA hasn't validated it"], found)

    def test_a_criterion_whose_whitespace_alone_changed_after_qa_ticked_it_is_not_flagged(self):
        body = tick_all(BODY).replace("Given a, when b, then c.", "Given a,  when b,\tthen  c.")
        self.assertEqual([], criteria.problems(body))


class WhoMayTick(unittest.TestCase):
    def test_qa_ticks_a_box_and_the_ledger_keeps_who_and_the_evidence(self):
        body = criteria.tick(BODY, 1, "qa-analyst", "run_x.py: 3 tests, OK")
        self.assertEqual([True, False], [c["ticked"] for c in criteria.parse(body)])
        self.assertEqual("run_x.py: 3 tests, OK", criteria.ledger(body)["1"]["evidence"])

    def test_the_developer_may_not_tick(self):
        with self.assertRaises(criteria.Refusal) as caught:
            criteria.tick(BODY, 1, "typescript-developer", "ran it")
        self.assertIn("only QA ticks", str(caught.exception))

    def test_a_tick_without_evidence_is_refused(self):
        with self.assertRaises(criteria.Refusal) as caught:
            criteria.tick(BODY, 1, "qa-analyst", "  ")
        self.assertIn("evidence", str(caught.exception))

    def test_a_tick_of_a_criterion_that_does_not_exist_is_refused(self):
        with self.assertRaises(criteria.Refusal):
            criteria.tick(BODY, 3, "qa-analyst", "x")

    def test_qa_may_untick_and_the_criterion_counts_as_unvalidated(self):
        body = criteria.untick(tick_all(BODY), 1, "qa-analyst")
        self.assertEqual([False, True], [c["ticked"] for c in criteria.parse(body)])
        self.assertNotIn("1", criteria.ledger(body))
        self.assertEqual(1, len(criteria.problems(body)))

    def test_the_developer_may_not_untick(self):
        with self.assertRaises(criteria.Refusal):
            criteria.untick(tick_all(BODY), 1, "typescript-developer")


class EditsToBoxes(unittest.TestCase):
    def test_a_developer_edit_that_changes_a_box_is_refused_naming_the_rule(self):
        new = BODY.replace("- [ ] 1.", "- [x] 1.")
        found = criteria.edit_problems(BODY, new, "typescript-developer")
        self.assertEqual(1, len(found), found)
        self.assertIn("only QA ticks", found[0])

    def test_a_business_analyst_edit_that_changes_a_box_is_refused(self):
        found = criteria.edit_problems(BODY, BODY.replace("- [ ] 1.", "- [x] 1."), "business-analyst")
        self.assertEqual(1, len(found), found)

    def test_an_edit_that_leaves_every_box_alone_is_allowed(self):
        self.assertEqual([], criteria.edit_problems(BODY, BODY.replace("tooling", "tooling, wiki"), "typescript-developer"))

    def test_qa_unticking_a_box_by_edit_is_allowed(self):
        self.assertEqual([], criteria.edit_problems(tick_all(BODY), tick_all(BODY).replace("- [x] 1.", "- [ ] 1."),
                                                    "qa-analyst"))

    def test_qa_ticking_a_box_by_edit_without_recording_it_is_refused(self):
        found = criteria.edit_problems(BODY, BODY.replace("- [ ] 1.", "- [x] 1."), "qa-analyst")
        self.assertEqual(["criterion 1 was ticked without a QA record: use criteria tick"], found)

    def test_a_changed_criterion_text_clears_its_tick_and_flags_it_for_revalidation(self):
        edited = tick_all(BODY).replace("then c.", "then c and z.")
        fresh, flagged = criteria.refresh(edited)
        self.assertEqual([False, True], [c["ticked"] for c in criteria.parse(fresh)])
        self.assertEqual(["criterion 1 changed after QA ticked it; QA must validate it again"], flagged)
        self.assertNotIn("1", criteria.ledger(fresh))

    def test_a_refresh_with_no_changed_text_changes_nothing(self):
        body = tick_all(BODY)
        self.assertEqual((body, []), criteria.refresh(body))


FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state = os.environ["FAKE_STATE"]
with open(state) as f:
    data = json.load(f)
if args[:1] == ["api"]:
    data["reads"] = data.get("reads", 0) + 1
    with open(state, "w") as f:
        json.dump(data, f)
    body = data["second_body"] if "second_body" in data and data["reads"] >= 2 else data["body"]
    if data["reads"] == 3 and "readback_body" in data:
        body = data["readback_body"]
    print(json.dumps({"number": 7, "state": "open", "body": body}))
elif args[:2] == ["issue", "comment"]:
    data.setdefault("comments", []).append(args[args.index("--body") + 1])
    with open(state, "w") as f:
        json.dump(data, f)
elif args[:2] == ["issue", "edit"]:
    with open(args[args.index("--body-file") + 1]) as f:
        data["body"] = f.read()
    data["edits"] = data.get("edits", 0) + 1
    with open(state, "w") as f:
        json.dump(data, f)
else:
    sys.exit(2)
"""


class WhatCannotBeHidden(unittest.TestCase):
    """QA's findings on #2398 (F1, F4, F9): a deleted or mangled criterion, a hostile ledger and a hostile role name
    never make the check pass or reach a terminal."""

    def after_qa_ticked_one(self):
        return criteria.tick(BODY, 1, "qa-analyst", "run_x.py: 3 tests, OK")

    def test_a_deleted_unticked_criterion_is_named_as_missing(self):
        body = self.after_qa_ticked_one().replace("- [ ] 2. Given d, when e, then f.\n", "")
        self.assertNotIn("Given d", body)
        found = criteria.problems(body)
        self.assertEqual(1, len(found), found)
        self.assertIn("criterion 2 is missing", found[0])

    def test_a_mangled_criterion_line_is_a_problem_naming_the_line(self):
        for mangled in ("* [ ] 2. Given d, when e, then f.", "- [ ] 2 Given d, when e, then f.",
                        "  - [ ] 2. Given d, when e, then f.", "- [] 2. Given d, when e, then f.",
                        "- [ ] 2.Given d, when e, then f."):
            with self.subTest(line=mangled):
                body = self.after_qa_ticked_one().replace("- [ ] 2. Given d, when e, then f.", mangled)
                found = criteria.problems(body)
                self.assertTrue(any("isn't a well-formed criterion" in line and mangled.strip() in line
                                    for line in found), found)

    def test_a_ledger_the_json_parser_cannot_nest_deep_enough_to_read_is_read_as_no_ledger(self):
        # Whether a parser raises RecursionError depends on the interpreter, so the parser is made to raise it.
        body = tick_all(BODY)
        with unittest.mock.patch.object(criteria.json, "loads", side_effect=RecursionError):
            try:
                found = criteria.ledger(body)
            except RecursionError:
                self.fail("ledger() raised RecursionError")
        self.assertEqual({}, found)

    def test_a_role_name_with_control_characters_is_not_printed_raw(self):
        body = tick_all(BODY).replace('"by": "qa-analyst"', '"by": "dev\\u001b[31m"', 1)
        found = criteria.problems(body)
        self.assertEqual(1, len(found), found)
        self.assertNotIn("\x1b", found[0])

    def test_a_crlf_body_keeps_its_line_endings_when_a_box_is_ticked(self):
        body = criteria.tick(BODY.replace("\n", "\r\n"), 1, "qa-analyst", "x")
        self.assertNotIn("\n", body.replace("\r\n", ""), "a bare line feed is left in the body")
        self.assertTrue(body.endswith("\r\n"))

    def test_the_ledger_remembers_which_criteria_the_task_has_through_a_refresh(self):
        removed = tick_all(BODY).replace("- [x] 2. Given d, when e, then f.\n", "")
        self.assertNotIn("Given d", removed)
        fresh, flagged = criteria.refresh(removed)
        self.assertEqual(["criterion 2 was removed; QA must confirm the task's criteria again"], flagged)
        self.assertEqual([], [line for line in criteria.problems(fresh) if "missing" in line])


KIT = os.path.realpath(os.path.join(here, "..", ".."))  # the .process folder
TICKING = ("The developer implements these criteria and does not tick them. QA ticks a box only after "
           "independently validating that criterion; an unticked box means not validated.")


def kit_text(path):
    """A kit file's text with its whitespace collapsed, so a re-wrapped sentence still matches."""
    with open(os.path.join(KIT, path), encoding="utf-8") as f:
        return " ".join(f.read().split())


class RulesInTheKit(unittest.TestCase):
    """#2316 criteria 1, 3 and 5: the checkbox form and the ownership rule are stated where the kit says, once."""

    def test_the_template_and_the_definitions_require_checkbox_criteria_and_the_ticking_paragraph(self):
        # Criterion 1.
        found = {path: ("`- [ ] <n>.`" in kit_text(path) or "- [ ] 1." in kit_text(path), TICKING in kit_text(path)
                        or "ticking paragraph" in kit_text(path))
                 for path in ("templates/task-issue.md", "definitions/definition-of-ready.md",
                              "definitions/definition-of-complete.md")}
        self.assertEqual({path: (True, True) for path in found}, found)
        self.assertIn(TICKING, kit_text("templates/task-issue.md"))
        self.assertIn(TICKING, kit_text("definitions/definition-of-complete.md"))

    def test_every_criterion_ticked_by_qa_proceeds_where_one_unticked_box_is_refused(self):
        # Criterion 3: Complete proceeds only because every box is ticked; the same body one tick short is refused.
        ticked = tick_all(BODY)
        self.assertEqual(([], 1), (criteria.problems(ticked),
                                   len(criteria.problems(ticked.replace("- [x] 2.", "- [ ] 2.")))))

    def test_the_ownership_rule_is_stated_once_and_every_role_file_points_to_it(self):
        # Criterion 5.
        rule = "Who edits the criteria boxes"
        files = ("definitions/definition-of-complete.md", "definitions/definition-of-ready.md",
                 "templates/task-issue.md", "roles/developer.md", "roles/qa-analyst.md", "roles/business-analyst.md")
        stated = [path for path in files if "Only QA ticks or unticks a box" in kit_text(path)]
        # The template and every role file point to the rule directly (definition-of-complete.md, with rule 5 or its
        # name); only the definition of ready, which states the checkbox form, points through the task template.
        direct = [path for path in files[1:] if "definition-of-complete.md" in kit_text(path)
                  and ("rule 5" in kit_text(path) or rule in kit_text(path))]
        via_template = "templates/task-issue.md" in direct and "task-issue.md" in kit_text(
            "definitions/definition-of-ready.md")
        pointing = [path for path in files[1:] if path in direct
                    or (path == "definitions/definition-of-ready.md" and via_template)]
        self.assertEqual((["definitions/definition-of-complete.md"], 1, list(files[1:])),
                         (stated, kit_text("definitions/definition-of-complete.md").count("**" + rule + ".**"),
                          pointing))


CHECKOUT = os.path.realpath(os.path.join(KIT, ".."))
PER_ROUND = ("In every round (the first build, and each fix round for QA, reviewer or code-review findings), every "
             "failing test of the round is written first and committed together as one failing commit, then all of "
             "the round's implementation is committed as the passing commit.")
NO_ALTERNATING = "Alternating test, implementation, test, implementation within a round is not allowed."
ONE_BEHAVIOR = ("Every behavior change has its own one-behavior test that fails on its assertion, for the expected "
                "reason, in the round's failing commit before the passing commit.")
QA_CHECK = ("QA checks per round that one failing commit holding every new test of the round is followed by the "
            "passing commit holding the implementation; a round whose commits alternate test and implementation "
            "fails condition 2, and QA names the commits.")
OLD_PHRASE = "criteria " + "in " + "order"  # built from parts so this file never holds the phrase


def between(path, start, end):
    """The kit text of `path` from the line starting with `start` up to the next line starting with `end`."""
    with open(os.path.join(KIT, path), encoding="utf-8") as f:
        lines = f.read().split("\n")
    first = next(i for i, line in enumerate(lines) if line.startswith(start))
    last = next((i for i, line in enumerate(lines) if i > first and line.startswith(end)), len(lines))
    return " ".join(" ".join(lines[first:last]).split())


def files_holding(phrase, folders, skip):
    """The checkout-relative paths of the UTF-8 text files under `folders` that hold `phrase`, leaving out `skip`."""
    found = []
    for folder in folders:
        for top, dirs, names in os.walk(os.path.join(CHECKOUT, folder)):
            dirs[:] = sorted(d for d in dirs if os.path.relpath(os.path.join(top, d), CHECKOUT) != skip)
            for name in sorted(names):
                path = os.path.join(top, name)
                try:
                    with open(path, encoding="utf-8") as f:
                        held = phrase in f.read()
                except UnicodeDecodeError:
                    continue
                if held:
                    found.append(os.path.relpath(path, CHECKOUT))
    return found


def condition_2(cell):
    """Cell 0 (the condition) or 1 (how it's checked) of definition-of-complete.md's condition 2 row."""
    return between("definitions/definition-of-complete.md", "| 2 |", "| 3 |").split(" | ")[1 + cell]


def red_then_green_rule():
    """developer.md section 2 and definition-of-complete.md condition 2, by path."""
    return {"roles/developer.md": between("roles/developer.md", "## 2. ", "## 3. "),
            "definitions/definition-of-complete.md": condition_2(0)}


class RedThenGreenPerRound(unittest.TestCase):
    """#2429 criteria 1, 2, 3, 5 and 6: all of a round's tests are red together, then all its implementation is green;
    the ticking paragraph no longer presents the criteria as a sequence."""

    def test_the_rule_states_each_rounds_tests_form_one_failing_commit_before_one_passing_commit(self):
        # Criterion 1.
        rule = red_then_green_rule()
        self.assertEqual({path: True for path in rule}, {path: PER_ROUND in text for path, text in rule.items()})

    def test_the_rule_forbids_alternating_test_and_implementation_within_a_round(self):
        # Criterion 2.
        rule = red_then_green_rule()
        self.assertEqual({path: True for path in rule}, {path: NO_ALTERNATING in text for path, text in rule.items()})

    def test_the_rule_keeps_each_behaviors_test_failing_on_its_assertion_in_the_rounds_failing_commit(self):
        # Criterion 3.
        rule = red_then_green_rule()
        self.assertEqual({path: True for path in rule}, {path: ONE_BEHAVIOR in text for path, text in rule.items()})

    def test_qa_checks_per_round_that_one_failing_commit_precedes_the_passing_commit_naming_the_commits(self):
        # Criterion 6.
        checks = {"roles/qa-analyst.md": between("roles/qa-analyst.md", "4. **", "5. **"),
                  "definitions/qa-gate.md": between("definitions/qa-gate.md", "- G8.", "- G9."),
                  "definition-of-complete.md condition 2, How it's checked": condition_2(1)}
        self.assertEqual({path: True for path in checks}, {path: QA_CHECK in text for path, text in checks.items()})

    def test_no_file_under_process_or_claude_holds_the_old_ticking_phrase(self):
        # Criterion 5. Plan records (.process/plans/) are plan-review's verbatim copies of the issue's own criteria,
        # issue text like the bodies criterion 7 protects, so they are left out, as project.json's portability scan
        # leaves them out. The folders are walked, not git-grepped, so the test also runs in an export with no .git.
        self.assertEqual([], files_holding(OLD_PHRASE, (".process", ".claude"), skip=".process/plans"))


class CommandLine(unittest.TestCase):
    def run_cli(self, args, body, **more):
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "gh")
            with open(fake, "w") as f:
                f.write(FAKE_GH)
            os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
            state = os.path.join(tmp, "state.json")
            with open(state, "w") as f:
                json.dump(dict({"body": body}, **more), f)
            env = {"PATH": tmp + os.pathsep + "/usr/bin:/bin", "FAKE_STATE": state, "HOME": tmp}
            done = subprocess.run([sys.executable, "-I", "-B", SCRIPT] + args, capture_output=True, text=True,
                                  env=env, cwd=tmp)
            with open(state) as f:
                return done, json.load(f)

    def test_check_exits_2_and_names_each_unticked_criterion(self):
        done, _ = self.run_cli(["check", "7"], BODY)
        self.assertEqual(2, done.returncode, done.stderr)
        self.assertIn("criterion 1", done.stderr)
        self.assertIn("criterion 2", done.stderr)

    def test_check_exits_0_when_qa_ticked_every_criterion(self):
        done, _ = self.run_cli(["check", "7"], tick_all(BODY))
        self.assertEqual(0, done.returncode, done.stderr)

    def test_tick_edits_the_issue_body(self):
        done, state = self.run_cli(["tick", "7", "1", "--by", "qa-analyst", "--evidence", "x: 3 tests"], BODY)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual(1, state.get("edits"))
        self.assertEqual([True, False], [c["ticked"] for c in criteria.parse(state["body"])])

    def test_verified_report_updates_all_boxes_once_and_rejects_changed_text(self):
        report = dict(issue=7,head="a"*40,criteria=[dict(criterion=c["text"],evidence="2 tests passed")
                                                   for c in criteria.parse(BODY)])
        with tempfile.NamedTemporaryFile(mode="w") as file:
            json.dump(report,file)
            file.flush()
            args = ["apply-qa","7",file.name,"--by","qa-analyst"]
            refused,unchanged = self.run_cli(args[:-1]+["developer"],BODY)
            self.assertEqual(refused.returncode,2)
            self.assertNotIn("edits",unchanged)
            done,state = self.run_cli(args,BODY)
            self.assertEqual(done.returncode,0,done.stderr)
            self.assertEqual(state["edits"],1)
            done,again = self.run_cli(args,state["body"])
            self.assertEqual(done.returncode,0,done.stderr)
            self.assertNotIn("edits",again)
            done,changed = self.run_cli(args,BODY.replace("Given a","Something else"))
            self.assertEqual(done.returncode,2)
            self.assertNotIn("edits",changed)
            done,state = self.run_cli(args,BODY,readback_body=BODY)
            self.assertEqual(done.returncode,2,done.stderr)
            self.assertIn("readback",done.stderr)
            self.assertEqual(state["edits"],1)
            for invalid in ([], dict(report, head=None), dict(report, criteria=None),
                    dict(report, criteria=[None]), dict(report, criteria=[
                        dict(row,evidence=3) for row in report["criteria"]]), dict(report, issue=8), dict(report, criteria=[
                    dict(row,evidence="") for row in report["criteria"]])):
                file.seek(0)
                file.truncate()
                json.dump(invalid,file)
                file.flush()
                done,state = self.run_cli(args,BODY)
                self.assertEqual(done.returncode,2,done.stderr)
                self.assertNotIn("Traceback",done.stderr)
                self.assertNotIn("edits",state)

    def test_an_issue_or_criterion_number_that_isnt_ascii_digits_is_refused_before_any_gh_call(self):
        for args in (["check", "7;id"], ["check", "-7"], ["check", "٧"], ["tick", "7", "١", "--by",
                     "qa-analyst", "--evidence", "x"], ["tick", "-1", "1", "--by", "qa-analyst", "--evidence", "x"]):
            with self.subTest(args=args):
                done, state = self.run_cli(args, BODY)
                self.assertEqual(1, done.returncode, done.stderr)
                self.assertNotIn("reads", state)
                self.assertNotIn("edits", state)

    def test_a_body_edited_while_a_tick_is_made_is_refused_and_loses_nothing(self):
        changed = BODY.replace("then c.", "then c and z.")
        done, state = self.run_cli(["tick", "7", "1", "--by", "qa-analyst", "--evidence", "x"], BODY,
                                   second_body=changed)
        self.assertEqual(2, done.returncode, done.stderr)
        self.assertIn("changed while", done.stderr)
        self.assertNotIn("edits", state)

    def test_a_refresh_flags_the_issue_with_a_comment_naming_the_criterion(self):
        changed = tick_all(BODY).replace("then c.", "then c and z.")
        done, state = self.run_cli(["refresh", "7"], changed)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual(1, len(state.get("comments", [])), state)
        self.assertIn("criterion 1", state["comments"][0])
        self.assertIn("validate it again", state["comments"][0])

    def test_a_developer_tick_is_refused_and_edits_nothing(self):
        done, state = self.run_cli(["tick", "7", "1", "--by", "typescript-developer", "--evidence", "x"], BODY)
        self.assertEqual(2, done.returncode, done.stderr)
        self.assertIn("only QA ticks", done.stderr)
        self.assertNotIn("edits", state)


if __name__ == "__main__":
    unittest.main(verbosity=2)
