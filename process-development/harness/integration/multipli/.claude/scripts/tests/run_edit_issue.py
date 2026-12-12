"""Tests for ../edit-issue.sh. Each test runs the script with the fake `gh` (fake-gh/) first on PATH, through
run_set_status.run, so no test calls GitHub and no real issue changes. The issues are synthetic: #5, #6 and #7, with
the database IDs 5005, 6006 and 7007. Each TestCase class covers one rule of edit_issue.py, named in its docstring.

Usage: python3 -I -B run_edit_issue.py [path/to/edit-issue.sh]   (default: ../edit-issue.sh)
"""
import datetime
import os
import shlex
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "..", ".process", "scripts", "tests")))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as edit-issue.sh's -B
import run_set_status as fake  # noqa: E402  (the fake-gh runner and scenarios)


script = os.path.join(here, "..", "edit-issue.sh")
if len(sys.argv) > 1 and sys.argv[1].endswith(".sh"):
    script = os.path.abspath(sys.argv.pop(1))  # unittest.main must not read the script path as a test name
USAGE_LINES = ["usage: edit-issue.sh body <n> <file|->",
               "       edit-issue.sh scope <n> <file|->",
               "       edit-issue.sh comment <n> <file|->",
               "       edit-issue.sh label <n> add|remove <label>",
               "       edit-issue.sh sub-issue <parent> <child>",
               "       edit-issue.sh blocked-by <n> <blocker>",
               "       edit-issue.sh unblock <n> <blocker>",
               "       edit-issue.sh close <n>",
               "       edit-issue.sh reopen <n>",
               "       edit-issue.sh milestone <n> <title>|none",
               "       edit-issue.sh iteration <n> <title>|none",
               "       edit-issue.sh status <n> <status>"]
USAGE = "\n".join(USAGE_LINES)
REPO = "DiscipledChurch/multipli"
BODY = "New body, café.\n\nRefs #471\n"


def record(number, **fields):
    return dict({"number": number, "id": number * 1000 + number, "state": "open", "type": None,
                 "labels": [{"name": "debt"}], "body": "old"}, **fields)


def issues(**flags):
    """A fake-gh state with the open issues #5, #6 and #7 and no comments, sub-issues or blockers."""
    return fake.scenario([], rest_issues={"5": record(5, type={"name": "Feature"}), "6": record(6, type={"name": "Feature"}), "7": record(7, state="closed")},
                         comments={"5": [{"body": "first"}]}, blocked_by={}, **flags)


def writes(calls):
    """Every call but the REST reads (`api <path>` with no method)."""
    return [c for c in calls if not (c[:1] == ["api"] and c[1:2] != ["-X"])]


def run(state, args, body=None, stdin=None):
    """Run the script; `{body}` in args is a file holding `body`; `stdin` is piped in through a /bin/sh wrapper.
    Returns (result, the body file's path)."""
    with tempfile.TemporaryDirectory(prefix="edit-issue-body-") as tmp:
        path = os.path.join(tmp, "body.md")
        with open(path, "wb") as f:
            f.write((body or "").encode("utf-8"))
        command = script
        if stdin is not None:
            command = os.path.join(tmp, "wrapper.sh")
            with open(os.path.join(tmp, "stdin.txt"), "wb") as f:
                f.write(stdin if isinstance(stdin, bytes) else stdin.encode("utf-8"))
            with open(command, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nexec %s \"$@\" < %s\n" % (shlex.quote(script),
                                                             shlex.quote(os.path.join(tmp, "stdin.txt"))))
            os.chmod(command, 0o755)
        result = fake.run([a.format(body=path) for a in args], state, command=command)
    return result, path


class ArgumentTests(unittest.TestCase):
    """main: argument checks before any gh call."""

    def test_wrong_arguments_print_the_usage_and_exit_1_without_a_gh_call(self):
        rows = [[], ["frobnicate", "5"], ["body", "5"], ["body", "0", "{body}"], ["body", "x", "{body}"],
                ["body", "5", "{body}", "extra"], ["label", "5", "toggle", "debt"], ["label", "5", "add"],
                ["close", "5", "extra"], ["reopen"], ["sub-issue", "5"], ["blocked-by", "5"],
                ["comment", "5", "{body}"], ["body", "5", "/no/such/file"], ["milestone", "5"], ["milestone", "x", "MVP"],
                ["milestone", "5", " "], ["iteration", "5"], ["iteration", "0", "MVP2"], ["iteration", "5", " "],
                ["status", "5"], ["status", "x", "Planned"], ["status", "5", "Planned", "extra"]]
        for args in rows:
            with self.subTest(args=args):
                result, _ = run(issues(), args, body="")
                self.assertEqual(1, result.code, result.err)
                self.assertEqual([], result.calls)
                self.assertTrue(result.err.startswith(USAGE.splitlines()[0]) or "edit-issue:" in result.err,
                                result.err)

    def test_the_usage_lists_every_verb(self):
        result, _ = run(issues(), [])
        self.assertEqual(1, result.code)
        self.assertEqual(USAGE, result.err.strip())

    def test_linking_an_issue_to_itself_is_refused_with_exit_2_and_no_gh_call(self):
        for verb in ("sub-issue", "blocked-by"):
            with self.subTest(verb=verb):
                result, _ = run(issues(), [verb, "5", "5"])
                self.assertEqual(2, result.code, result.err)
                self.assertIn("can't link #5 to itself", result.err)
                self.assertEqual([], result.calls)


class BodyTests(unittest.TestCase):
    """edit_issue.set_body: one `gh issue edit --body-file`, then the REST record read back."""

    def test_a_body_file_replaces_the_body_and_reads_it_back(self):
        result, path = run(issues(), ["body", "5", "{body}"], body=BODY)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["issue", "edit", "5", "--repo", REPO, "--body-file", path],
                          ["api", "repos/%s/issues/5" % REPO]], result.calls)
        self.assertEqual(BODY, result.final["rest_issues"]["5"]["body"])
        self.assertEqual("#5 body: updated", result.out.strip())

    def test_the_body_from_stdin_is_written_through_a_temporary_file(self):
        result, _ = run(issues(), ["body", "5", "-"], stdin=BODY)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["issue", "edit", "5", "--repo", REPO, "--body-file"]], [c[:6] for c in result.calls[:1]])
        self.assertEqual(BODY, result.final["rest_issues"]["5"]["body"])

    def test_a_body_that_is_not_utf8_is_refused_with_exit_1_and_no_gh_call(self):
        result, _ = run(issues(), ["body", "5", "-"], stdin=b"\xff\xfe")
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([], result.calls)


class CommentTests(unittest.TestCase):
    """edit_issue.add_comment: one `gh issue comment --body-file`, then the comments read back."""

    def test_a_comment_is_added_and_read_back_as_the_last_comment(self):
        result, path = run(issues(), ["comment", "5", "{body}"], body=BODY)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["issue", "comment", "5", "--repo", REPO, "--body-file", path],
                          ["api", "repos/%s/issues/5/comments?per_page=100&page=1" % REPO]], result.calls)
        self.assertEqual(["first", BODY], [c["body"] for c in result.final["comments"]["5"]])
        self.assertEqual("#5 comment: added", result.out.strip())

    def test_a_blank_comment_is_refused_with_exit_1_and_no_gh_call(self):
        result, _ = run(issues(), ["comment", "5", "{body}"], body=" \n")
        self.assertEqual(1, result.code, result.err)
        self.assertEqual([], result.calls)


class LabelTests(unittest.TestCase):
    """edit_issue.change_label: one `gh issue edit --add-label|--remove-label`, then the labels read back."""

    def test_a_label_is_added_and_read_back(self):
        result, _ = run(issues(), ["label", "5", "add", "tooling"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["issue", "edit", "5", "--repo", REPO, "--add-label", "tooling"],
                          ["api", "repos/%s/issues/5" % REPO]], result.calls)
        self.assertEqual(["debt", "tooling"], [x["name"] for x in result.final["rest_issues"]["5"]["labels"]])
        self.assertEqual("#5 label tooling: added", result.out.strip())

    def test_a_label_is_removed_and_read_back(self):
        result, _ = run(issues(), ["label", "5", "remove", "debt"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["issue", "edit", "5", "--repo", REPO, "--remove-label", "debt"],
                          ["api", "repos/%s/issues/5" % REPO]], result.calls)
        self.assertEqual([], result.final["rest_issues"]["5"]["labels"])
        self.assertEqual("#5 label debt: removed", result.out.strip())


class LinkTests(unittest.TestCase):
    """edit_issue.link: both issues are read (the child's or blocker's database ID too), then one POST, then the listing read back."""

    def test_a_sub_issue_is_linked_by_its_database_id_and_read_back(self):
        result, _ = run(issues(), ["sub-issue", "5", "6"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["api", "repos/%s/issues/5" % REPO], ["api", "repos/%s/issues/6" % REPO],
                          ["api", "-X", "POST", "repos/%s/issues/5/sub_issues" % REPO, "-F", "sub_issue_id=6006"],
                          ["api", "repos/%s/issues/5/sub_issues?per_page=100&page=1" % REPO]], result.calls)
        self.assertEqual([6], [x["number"] for x in result.final["sub_issues"]["5"]])
        self.assertEqual("#6 is a sub-issue of #5", result.out.strip())

    def test_a_blocker_is_linked_by_its_database_id_and_read_back(self):
        result, _ = run(issues(), ["blocked-by", "5", "6"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["api", "-X", "POST", "repos/%s/issues/5/dependencies/blocked_by" % REPO,
                           "-F", "issue_id=6006"]], writes(result.calls))
        self.assertEqual([6], [x["number"] for x in result.final["blocked_by"]["5"]])
        self.assertEqual("#5 is blocked by #6", result.out.strip())

    def test_bug_cannot_block_task_even_when_both_exist(self):
        scenario = issues()
        scenario["rest_issues"].update({"2359": record(2359, type={"name": "Task"}, parent=5),
                                        "3030": record(3030, type={"name": "Bug"})})
        result, _ = run(scenario, ["blocked-by", "2359", "3030"])
        self.assertEqual(2, result.code, result.err)
        self.assertEqual([], writes(result.calls))

    def test_unblock_removes_only_the_selected_edge_and_can_be_repeated(self):
        scenario = issues()
        scenario["blocked_by"]["5"] = [scenario["rest_issues"][n] for n in ("6", "7")]
        result, _ = run(scenario, ["unblock", "5", "6"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([7], [r["number"] for r in result.final["blocked_by"]["5"]])
        again, _ = run(result.final, ["unblock", "5", "6"])
        self.assertEqual(0, again.code, again.err)
        self.assertEqual([], writes(again.calls))

    def test_blocking_question_must_name_the_target_in_what_it_blocks(self):
        for content, code in (("#5, #17", 0), ("Nothing", 2), ("#50", 2), ("Does not block #5", 2)):
            scenario = issues()
            scenario["rest_issues"]["6"].update(type={"name": "Question"}, body="### What it blocks\n\n" + content)
            result, _ = run(scenario, ["blocked-by", "5", "6"])
            self.assertEqual(code, result.code, result.err)
            if code:
                self.assertEqual([], writes(result.calls))

    def test_cross_feature_requirement_edit_links_only_the_features(self):
        scenario = issues()
        scenario["rest_issues"].update({"8": record(8, type={"name": "Requirement"}, parent=5),
                                        "9": record(9, type={"name": "Requirement"}, parent=6)})
        result, _ = run(scenario, ["blocked-by", "8", "9"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual({"5": [scenario["rest_issues"]["6"]]}, result.final["blocked_by"])

    def test_question_label_overrides_the_blockers_native_type(self):
        for content, code in (("#5", 0), ("Nothing", 2)):
            with self.subTest(content=content):
                scenario = issues()
                scenario["rest_issues"]["6"].update(labels=[{"name": "question"}], body="### What it blocks\n\n" + content)
                result, _ = run(scenario, ["blocked-by", "5", "6"])
                self.assertEqual(code, result.code, result.err)
                if code:
                    self.assertEqual([], writes(result.calls))

    def test_feature_and_bug_peers_must_be_top_level(self):
        for kind in ("Feature", "Bug"):
            with self.subTest(kind=kind):
                scenario = issues()
                for number in ("5", "6"):
                    scenario["rest_issues"][number].update(type={"name": kind}, parent=7)
                result, _ = run(scenario, ["blocked-by", "5", "6"])
                self.assertEqual(2, result.code, result.err)
                self.assertEqual([], writes(result.calls))

    def test_unblock_fails_when_readback_still_lists_the_blocker(self):
        scenario = issues(write_noop=True)
        scenario["blocked_by"]["5"] = [scenario["rest_issues"]["6"]]
        result, _ = run(scenario, ["unblock", "5", "6"])
        self.assertEqual(3, result.code, result.err)
        self.assertIn("still lists #6", result.err)

    def test_an_issue_that_does_not_exist_exits_3_before_any_write(self):
        result, _ = run(issues(), ["blocked-by", "5", "99"])
        self.assertEqual(3, result.code, result.err)
        self.assertEqual([], writes(result.calls))

    def test_a_missing_parent_or_blocked_issue_or_child_exits_3_before_any_write(self):
        for args in (["sub-issue", "99", "6"], ["sub-issue", "5", "99"], ["blocked-by", "99", "6"]):
            with self.subTest(args=args):
                result, _ = run(issues(), args)
                self.assertEqual(3, result.code, result.err)
                self.assertEqual([], writes(result.calls))
                self.assertEqual({}, result.final.get("sub_issues", {}))
                self.assertEqual({}, result.final.get("blocked_by", {}))


class StateTests(unittest.TestCase):
    """edit_issue.set_state: one `gh issue close|reopen`, then the state read back."""

    def test_close_closes_an_open_issue_and_reads_it_back(self):
        result, _ = run(issues(), ["close", "5"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["issue", "close", "5", "--repo", REPO], ["api", "repos/%s/issues/5" % REPO]],
                         result.calls)
        self.assertEqual("closed", result.final["rest_issues"]["5"]["state"])
        self.assertEqual("#5 state: closed", result.out.strip())

    def test_reopen_reopens_a_closed_issue_and_reads_it_back(self):
        result, _ = run(issues(), ["reopen", "7"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["issue", "reopen", "7", "--repo", REPO], ["api", "repos/%s/issues/7" % REPO]],
                         result.calls)
        self.assertEqual("open", result.final["rest_issues"]["7"]["state"])
        self.assertEqual("#7 state: open", result.out.strip())


def mutations(calls):
    """The GraphQL mutations among the calls."""
    return [c for c in calls if c[:2] == ["api", "graphql"] and any(a.startswith("query=mutation") for a in c)]


def on_project(**item_fields):
    """A fake-gh state with issue #5 on the project (its item holds item_fields) and the issues of issues()."""
    item = dict(fake.item(5, "Todo"), **item_fields)
    return fake.scenario([item], rest_issues={"5": record(5, type={"name": "Feature"}, milestone={"title": "MVP"}), "6": record(6),
                                              "7": record(7, state="closed")}, comments={}, blocked_by={})


class MilestoneTests(unittest.TestCase):
    """edit_issue.set_milestone: an open milestone's title, or none; one `gh issue edit`, then the REST milestone read back."""

    def test_a_milestone_is_set_and_read_back(self):
        milestones = [{"title": f"Release {i}", "state": "open"} for i in range(100)]
        milestones.append({"title": "Preview", "state": "open"})
        for pages, state in [(1, issues()), (2, issues(milestones=milestones))]:
            with self.subTest(pages=pages):
                result, _ = run(state, ["milestone", "5", "Preview"])
                self.assertEqual(0, result.code, result.err)
                listing = [["api", f"repos/{REPO}/milestones?per_page=100&page={n}"] for n in range(1, pages + 1)]
                self.assertEqual(listing + [["issue", "edit", "5", "--repo", REPO, "--milestone", "Preview"],
                                            ["api", "repos/%s/issues/5" % REPO]], result.calls)
                self.assertEqual({"title": "Preview"}, result.final["rest_issues"]["5"]["milestone"])
                self.assertEqual("#5 milestone: Preview", result.out.strip())

    def test_none_removes_the_milestone_and_reads_it_back(self):
        result, _ = run(on_project(), ["milestone", "5", "none"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([["issue", "edit", "5", "--repo", REPO, "--remove-milestone"], ["api", "repos/%s/issues/5" % REPO]],
                         result.calls)
        self.assertIsNone(result.final["rest_issues"]["5"]["milestone"])
        self.assertEqual("#5 milestone: none", result.out.strip())

    def test_a_milestone_that_is_not_open_is_refused_with_exit_2_and_no_write(self):
        state = issues(milestones=[{"title": "MVP", "state": "open"}, {"title": "Old", "state": "closed"}])
        for title in ("Nope", "Old"):
            with self.subTest(title=title):
                result, _ = run(state, ["milestone", "5", title])
                self.assertEqual(2, result.code, result.err)
                self.assertIn("is not an open milestone", result.err)
                self.assertEqual([], writes(result.calls))

    def test_a_removal_that_changes_nothing_fails_the_read_back_with_exit_3(self):
        result, _ = run(dict(on_project(), write_noop=True), ["milestone", "5", "none"])
        self.assertEqual(3, result.code, result.err)


class IterationTests(unittest.TestCase):
    """edit_issue.set_iteration: never into the current iteration (#2337), only out of it; one mutation, then the
    item's Iteration read back. The fake gh's MVP1 holds today."""

    def test_an_issue_in_the_current_iteration_moves_to_a_later_one_and_reads_it_back(self):
        result, _ = run(on_project(iteration="MVP1"), ["iteration", "5", "MVP2"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(1, len(mutations(result.calls)))
        self.assertIn("updateProjectV2ItemFieldValue", " ".join(mutations(result.calls)[0]))
        self.assertIn("iteration=it_mvp2", mutations(result.calls)[0])
        self.assertEqual("MVP2", next(i for i in result.final["items"] if i["id"] == "PVTI_multipli_5")["iteration"])
        self.assertEqual("#5 iteration: MVP2", result.out.strip())

    def test_none_clears_the_iteration_and_reads_it_back(self):
        result, _ = run(on_project(iteration="MVP1"), ["iteration", "5", "none"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(1, len(mutations(result.calls)))
        self.assertIn("clearProjectV2ItemFieldValue", " ".join(mutations(result.calls)[0]))
        self.assertNotIn("iteration", next(i for i in result.final["items"] if i["id"] == "PVTI_multipli_5"))
        self.assertEqual("#5 iteration: none (backlog)", result.out.strip())

    def test_the_current_iteration_and_an_unknown_one_are_refused_with_exit_2_before_any_write(self):
        for title, why in (("MVP1", "current iteration"), ("Nope", "no iteration")):
            with self.subTest(title=title):
                result, _ = run(on_project(iteration="MVP2"), ["iteration", "5", title])
                self.assertEqual(2, result.code, result.err)
                self.assertIn(why, result.err)
                self.assertEqual([], mutations(result.calls))
                self.assertEqual([], writes(result.calls))
                self.assertEqual("MVP2", next(i for i in result.final["items"]
                                              if i["id"] == "PVTI_multipli_5")["iteration"])

    def test_a_mutation_that_changes_nothing_or_fails_exits_3(self):
        for flag in ("iteration_noop", "fail_iteration_mutation"):
            with self.subTest(flag=flag):
                result, _ = run(dict(on_project(iteration="MVP1"), **{flag: True}), ["iteration", "5", "MVP2"])
                self.assertEqual(3, result.code, result.err)
                self.assertTrue(result.err.startswith("edit-issue: "), result.err)


def iteration_field(*spans):
    """The Iteration field with one iteration per (title, first day, days), the first day counted from today."""
    today = datetime.date.today()
    return {"id": "PVTIF_test_iteration", "configuration": {"completedIterations": [], "iterations": [
        {"id": "it_" + title, "title": title, "startDate": (today + datetime.timedelta(days=first)).isoformat(),
         "duration": days} for title, first, days in spans]}}


class CurrentIterationDayTests(unittest.TestCase):
    """The day's edges of the current iteration, through edit-issue.sh with the fake gh's field dated from today: an
    iteration's start day is inside it, the day before is the previous iteration's last, and a day in none refuses."""

    def moved(self, field, title, **item_fields):
        return run(dict(on_project(**item_fields), iteration_field=field), ["iteration", "5", title])

    def test_an_iteration_that_starts_today_is_the_current_one_and_is_refused(self):
        field = iteration_field(("Past", -14, 14), ("Now", 0, 14), ("Next", 14, 14))
        result, _ = self.moved(field, "Now", iteration="Next")
        self.assertEqual(2, result.code, result.err)
        self.assertIn("current iteration", result.err)
        self.assertEqual([], mutations(result.calls))

    def test_an_iteration_that_ended_yesterday_is_not_the_current_one_and_is_allowed(self):
        field = iteration_field(("Past", -14, 14), ("Now", 0, 14), ("Next", 14, 14))
        result, _ = self.moved(field, "Past", iteration="Now")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("Past", next(i for i in result.final["items"] if i["id"] == "PVTI_multipli_5")["iteration"])
        self.assertEqual("#5 iteration: Past", result.out.strip())

    def test_a_day_in_no_iteration_refuses_before_any_write(self):
        field = iteration_field(("Past", -30, 14), ("Next", 1, 14))
        result, _ = self.moved(field, "Next", iteration="Past")
        self.assertEqual(2, result.code, result.err)
        self.assertIn("is in no iteration", result.err)
        self.assertEqual([], mutations(result.calls))
        self.assertEqual([], writes(result.calls))


class StatusTests(unittest.TestCase):
    """edit_issue's status verb is set-status.sh's: its rules and its read-back."""

    def test_a_status_is_set_and_read_back(self):
        result, _ = run(on_project(), ["status", "5", "Planned"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("#5 Status: Planned", result.out.strip())
        self.assertEqual("Planned", next(i for i in result.final["items"] if i["id"] == "PVTI_multipli_5")["status"])

    def test_a_status_the_lifecycle_refuses_exits_2_with_no_write(self):
        result, _ = run(on_project(), ["status", "5", "Done"])
        self.assertEqual(2, result.code, result.err)
        self.assertIn("Only the user sets Done.", result.err)

    def test_a_status_that_changes_nothing_fails_the_read_back_with_exit_3(self):
        result, _ = run(dict(on_project(), edit_noop=True), ["status", "5", "Planned"])
        self.assertEqual(3, result.code, result.err)


class DocsTests(unittest.TestCase):
    """Criterion 9: the tracker note and the two roles name the script; the note names the new verbs."""

    ROOT = os.path.abspath(os.path.join(here, "..", "..", ".."))

    def text(self, relative):
        with open(os.path.join(self.ROOT, relative), encoding="utf-8") as f:
            return f.read()

    def test_docs_name_edit_issue_script(self):
        for relative, script in ((".process/project/issue-tracker.md", ".claude/scripts/edit-issue.sh"),
                                 (".process/roles/project-manager.md", "/run/process-kit/scripts/edit-issue.sh"),
                                 (".process/roles/business-analyst.md", "/run/process-kit/scripts/edit-issue.sh")):
            with self.subTest(file=relative):
                self.assertIn(script, self.text(relative))
        for verb in ("milestone <n> <title>|none", "iteration <n> <title>|none", "status <n> <status>"):
            with self.subTest(verb=verb):
                self.assertIn(verb, self.text(".process/project/issue-tracker.md"))


class FailureTests(unittest.TestCase):
    """edit_issue.main: a failed or ineffective write exits 3 with one line and no traceback."""

    ROWS = [["body", "5", "{body}"], ["comment", "5", "{body}"], ["label", "5", "add", "tooling"],
            ["milestone", "5", "MVP"],
            ["label", "5", "remove", "debt"], ["sub-issue", "5", "6"], ["blocked-by", "5", "6"], ["close", "5"],
            ["reopen", "7"]]

    def check(self, flag):
        for args in self.ROWS:
            with self.subTest(args=args):
                result, _ = run(issues(**{flag: True}), args, body=BODY)
                self.assertEqual(3, result.code, result.err)
                self.assertNotIn("Traceback", result.err)
                self.assertTrue(result.err.startswith("edit-issue: "), result.err)

    def test_a_gh_write_that_fails_exits_3(self):
        self.check("fail_issue_write")

    def test_a_write_that_changes_nothing_fails_the_read_back_with_exit_3(self):
        self.check("write_noop")


if __name__ == "__main__":
    unittest.main()
