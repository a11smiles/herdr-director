"""Tests for ../set-verdict and the shared ../../../../scripts/status_write.py. Each test copies the scripts into a
scratch project (.process/adapters/codex/scripts, .process/scripts and .claude/hooks/lib) beside a project.json it
writes, and runs set-verdict with the fake gh (fake-gh/) first on PATH, so no test reaches GitHub or any host. The data
is synthetic: issue #5 in example-org/example-repo, on project 3 of example-owner. The fake answers from a scenario
JSON file and logs every call; a test reads the log to count and check the calls. Each TestCase class covers one
acceptance criterion of #2356, named in its docstring, with a passing case and a refused or failing case.

Usage: python3 -I -B run_set_verdict.py
"""
import base64
import collections
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
CODEX_SCRIPTS = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(CODEX_SCRIPTS))))
KIT = os.path.join(ROOT, ".process", "scripts")
FAKE_DIR = os.path.join(HERE, "fake-gh")
WRAPPER = os.path.join(CODEX_SCRIPTS, "set-verdict")
SCRIPT = os.path.join(CODEX_SCRIPTS, "set-verdict.py")
MODULE = os.path.join(KIT, "status_write.py")

SLUG = "example-org/example-repo"
OWNER = "example-owner"
NUMBER = 3
HEAD = "0123456789abcdef0123456789abcdef01234567"
OTHER_HEAD = "f" * 40
ISSUE = 5
PROJECT_ID = "PVT_example"
ITEM_ID = "PVTI_example"
FIELD_ID = "PVTSSF_example"
MARKER = re.compile(r"^<!-- review-verdict head=([0-9a-f]{40}) verdict=(.+) at=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) -->$")
Result = collections.namedtuple("Result", "code out err calls tmp folder")


def fixture(slug=SLUG, owner=OWNER, number=NUMBER, field="Status", ok="Ready", bad="Not Ready", complete="Complete",
            reviewer="example-reviewer", codex=True):
    """A project.json in the real shape; every project value a parameter, so a test can rename each."""
    statuses = [{"name": "Todo", "setBy": ["example-lead"]}, {"name": complete, "setBy": ["example-lead"]},
                {"name": ok, "setBy": [reviewer]}, {"name": bad, "setBy": [reviewer]},
                {"name": "Done", "setBy": ["example-boss"]}, {"name": "Asked", "setBy": ["example-lead"]}]
    data = {"repository": {"host": "github", "slug": slug, "defaultBranch": "main"},
            "owners": {name: ["x"] for name in ("example-lead", reviewer, "example-boss")},
            "tracker": {"kind": "github-project", "owner": owner, "number": number, "title": "Example",
                        "statusField": field, "statuses": statuses, "scriptSetBy": ["example-lead"],
                        "completion": {"status": complete, "finished": [complete, ok, "Done"]},
                        "questions": {"type": "Question", "statuses": ["Asked"]}}}
    if codex:
        data["codex"] = {"role": "reviews", "reviewer": reviewer}
    return data


def options(names):
    return [{"id": "opt_" + name, "name": name} for name in names]


def read_json(status="Complete", heads=(HEAD,), comments=(), on_project=True, field="Status", owner=OWNER,
              number=NUMBER, names=("Todo", "Complete", "Ready", "Not Ready", "Done", "Merged"), decoy_number=99,
              decoy_owner=None, total=None):
    """The one aliased read's answer. A decoy item on another project and a closed and a merged PR are always there:
    only the right project item and the open PRs may count. The decoy is on project decoy_number of decoy_owner
    (default: the right owner); a decoy with the right number and another owner must not count either. total
    overrides the closing PRs' totalCount (a truncated list)."""
    nodes = [{"id": "PVTI_decoy", "project": {"number": decoy_number, "owner": {"login": decoy_owner or owner}},
              "fieldValueByName": {"name": "Done"}}]
    if on_project:
        nodes.append({"id": ITEM_ID, "project": {"number": number, "owner": {"login": owner}},
                      "fieldValueByName": None if status is None else {"name": status}})
    prs = [{"number": 41, "state": "CLOSED", "headRefOid": OTHER_HEAD}, {"number": 42, "state": "MERGED",
                                                                       "headRefOid": OTHER_HEAD}]
    prs += [{"number": 50 + i, "state": "OPEN", "headRefOid": head} for i, head in enumerate(heads)]
    return {"data": {"repository": {"issue": {
        "projectItems": {"nodes": nodes},
        "closedByPullRequestsReferences": {"totalCount": len(prs) if total is None else total, "nodes": prs},
        "comments": {"nodes": [{"body": body} for body in comments]}}},
        "board": {"projectV2": {"id": PROJECT_ID, "field": {"id": FIELD_ID, "name": field,
                                                           "options": options(names)}}}}}


def mutation_json():
    return {"data": {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": ITEM_ID}}}}


def readback_json(name):
    return {"data": {"node": {"fieldValueByName": {"name": name}}}}


def scenario(verdict="Ready", **read):
    """The happy path for the verdict: every one of the four calls answers."""
    return {"read": {"json": read_json(**read)}, "comment": {"stdout": "https://example.invalid/comment/1\n"},
            "mutation": {"json": mutation_json()}, "readback": {"json": readback_json(verdict)}}


def marker_line(verdict="Ready", head=HEAD, at="2026-01-02T03:04:05Z"):
    return "<!-- review-verdict head=%s verdict=%s at=%s -->" % (head, verdict, at)


def copy_script(tmp, project=None):
    """Copy the scripts into tmp as a project of its own, with project.json (a dictionary or a string); the path of
    the copied set-verdict."""
    codex = os.path.join(tmp, ".process", "adapters", "codex", "scripts")
    scripts = os.path.join(tmp, ".process", "scripts")
    os.makedirs(codex)
    os.makedirs(scripts)
    for name in ("set-verdict", "set-verdict.py"):
        shutil.copy(os.path.join(CODEX_SCRIPTS, name), codex)
    for name in ("set_status.py", "criteria.py", "status_write.py", "tracker_project.py", "train_project.py",
                 "gh_process.py", "board.py"):
        shutil.copy(os.path.join(KIT, name), scripts)
    project = fixture() if project is None else project
    with open(os.path.join(tmp, ".process", "project.json"), "w", encoding="utf-8") as f:
        f.write(project if isinstance(project, str) else json.dumps(project))
    shutil.copytree(os.path.join(ROOT, ".claude", "hooks", "lib"), os.path.join(tmp, ".claude", "hooks", "lib"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    return os.path.join(codex, "set-verdict")


class Case(unittest.TestCase):
    """Runs set-verdict in a scratch project; `go` returns a Result."""

    def go(self, args, plan=None, project=None, cwd=None, files=None, timeout=60, direct=False):
        """Run the copied wrapper. By default through `bash`: executing a file just written costs the operating system
        about 2 s of first-run checks, and a test would pay it on every run. Only `direct=True` executes the file
        itself, as a user does (the wrapper's own test)."""
        tmp = tempfile.mkdtemp(prefix="set-verdict-tests-")
        self.addCleanup(shutil.rmtree, tmp, True)
        command = copy_script(tmp, project)
        bin_dir = os.path.join(tmp, "bin")
        os.mkdir(bin_dir)
        os.symlink(sys.executable, os.path.join(bin_dir, "python3"))
        scratch = os.path.join(tmp, "tmpdir")
        os.mkdir(scratch)
        work = os.path.join(tmp, "work")
        os.mkdir(work)
        for name, data in (files or {}).items():
            with open(os.path.join(work, name), "wb") as f:
                f.write(data)
        path = os.pathsep.join([FAKE_DIR, bin_dir, "/usr/bin", "/bin"])
        if shutil.which("gh", path=path) != os.path.join(FAKE_DIR, "gh"):
            raise RuntimeError("refusing to run: the first gh on PATH is not the fake")
        plan_file, log_file = os.path.join(tmp, "scenario.json"), os.path.join(tmp, "calls.jsonl")
        with open(plan_file, "w") as f:
            json.dump(scenario() if plan is None else plan, f)
        with open(log_file, "w"):
            pass
        env = {"PATH": path, "TMPDIR": scratch, "FAKE_GH_SCENARIO": plan_file, "FAKE_GH_LOG": log_file}
        prefix = [] if direct else ["bash"]
        done = subprocess.run([*prefix, command, *args], capture_output=True, cwd=cwd or work, env=env, timeout=timeout)
        with open(log_file) as f:
            calls = [json.loads(line) for line in f if line.strip()]
        for call in calls:
            call["text"] = None if call["body"] is None else base64.b64decode(call["body"])
        base = os.path.join(scratch, "process", "set-verdict")
        folders = [os.path.join(base, name) for name in sorted(os.listdir(base))] if os.path.isdir(base) else []
        return Result(done.returncode, done.stdout.decode(), done.stderr.decode(), calls, tmp,
                      folders[0] if folders else None)

    def kinds(self, result):
        return [call["kind"] for call in result.calls]

    def posted(self, result):
        """The bytes of the one posted comment."""
        found = [call["text"] for call in result.calls if call["kind"] == "comment"]
        self.assertEqual(len(found), 1, result.calls)
        return found[0]

    def read_file(self, result, name):
        with open(os.path.join(result.folder, name), "rb") as f:
            return f.read()


def ready_args(extra=()):
    return [str(ISSUE), "Ready", "--head", HEAD, *extra]


def not_ready_args(file="why.md", extra=()):
    return [str(ISSUE), "Not Ready", "--head", HEAD, "--comment-file", file, *extra]


FINDINGS = b"Findings:\n- one\n"


class TestWhereItLives(Case):
    """Criterion 1 and 7's wrapper: the entry point exists, is executable and has the ready-check form."""

    def test_wrapper_exists_executable_and_runs(self):
        self.assertTrue(os.stat(WRAPPER).st_mode & stat.S_IXUSR)
        result = self.go(ready_args(), direct=True)
        self.assertEqual(result.code, 0, result.out + result.err)

    def test_wrapper_text_is_the_ready_check_form(self):
        with open(WRAPPER) as f:
            lines = f.read().splitlines()
        with open(os.path.join(KIT, "ready-check")) as f:
            theirs = f.read().splitlines()
        self.assertEqual(lines[0], "#!/usr/bin/env bash")
        self.assertEqual(lines[-1], 'exec python3 -I -B "$(dirname "$0")/set-verdict.py" "$@"')
        self.assertEqual(theirs[-1].replace("ready-check.py", "set-verdict.py"), lines[-1])
        self.assertTrue(all(line.startswith("#") for line in lines[:-1]))


class TestArguments(Case):
    """Criterion 2: the usage; every other verdict, head or issue is exit 1 before any gh call."""

    def test_both_verdicts_and_an_upper_case_head_are_accepted_and_lower_cased(self):
        self.assertEqual(self.go(ready_args()).code, 0)
        result = self.go(not_ready_args(), plan=scenario("Not Ready"), files={"why.md": FINDINGS})
        self.assertEqual(result.code, 0, result.out + result.err)
        upper = self.go([str(ISSUE), "Ready", "--head", HEAD.upper()])
        self.assertEqual(upper.code, 0, upper.out + upper.err)
        self.assertIn(marker_line(head=HEAD).split(" at=")[0].encode(), self.posted(upper))
        self.assertNotIn(HEAD.upper().encode(), self.posted(upper))

    def test_refused_arguments_are_exit_1_with_no_gh_call(self):
        cases = {"Done": [str(ISSUE), "Done", "--head", HEAD], "Complete": [str(ISSUE), "Complete", "--head", HEAD],
                 "ready lower case": [str(ISSUE), "ready", "--head", HEAD],
                 "39 hex": [str(ISSUE), "Ready", "--head", HEAD[:-1]],
                 "41 hex": [str(ISSUE), "Ready", "--head", HEAD + "0"],
                 "not hex": [str(ISSUE), "Ready", "--head", "g" + HEAD[1:]],
                 "issue not a number": ["five", "Ready", "--head", HEAD],
                 "issue zero": ["0", "Ready", "--head", HEAD], "no head": [str(ISSUE), "Ready"],
                 "no arguments": [], "unknown flag": [str(ISSUE), "Ready", "--head", HEAD, "--force"],
                 "Not Ready without a file": [str(ISSUE), "Not Ready", "--head", HEAD],
                 "Ready with a file": ready_args(["--comment-file", "why.md"]),
                 "an extra positional": [str(ISSUE), "Ready", "extra", "--head", HEAD],
                 "a head given twice": ready_args(["--head", OTHER_HEAD]),
                 "the same head given twice": ready_args(["--head", HEAD]),
                 "a comment file given twice": not_ready_args(extra=["--comment-file", "why.md"])}
        for name, args in cases.items():
            with self.subTest(name):
                result = self.go(args, files={"why.md": FINDINGS})
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertEqual(result.calls, [])
                self.assertIn("usage:", result.err)

    def test_the_verdict_is_a_list_membership_not_a_substring(self):
        for verdict in ("Ready Not", "Ready,Not Ready", "Not", "Ready Not Ready"):
            with self.subTest(verdict):
                result = self.go([str(ISSUE), verdict, "--head", HEAD, "--comment-file", "why.md"],
                                 files={"why.md": FINDINGS})
                self.assertEqual((result.code, result.calls), (1, []), result.out + result.err)
                self.assertIn("the verdict must be one of", result.err)

    def test_a_status_only_the_lead_sets_is_not_a_verdict(self):
        self.assertEqual(self.go([str(ISSUE), "Todo", "--head", HEAD]).code, 1)


class TestNothingMoved(Case):
    """Criterion 3: one read; a wrong Status or head, or no single open PR, writes nothing and exits 2."""

    def refused(self, result, calls=1):
        self.assertEqual(result.code, 2, result.out + result.err)
        self.assertEqual(self.kinds(result), ["read"] * calls)

    def test_status_complete_and_the_matching_head_proceed(self):
        result = self.go(ready_args())
        self.assertEqual(self.kinds(result), ["read", "comment", "mutation", "readback"])

    def test_a_wrong_status_names_only_the_status(self):
        result = self.go(ready_args(), plan=scenario(status="Todo"))
        self.refused(result)
        self.assertIn("Todo", result.out)
        self.assertNotIn(OTHER_HEAD, result.out)
        self.assertNotIn("head is", result.out)

    def test_a_wrong_head_names_only_the_head(self):
        result = self.go(ready_args(), plan=scenario(heads=(OTHER_HEAD,)))
        self.refused(result)
        self.assertIn(OTHER_HEAD, result.out)
        self.assertNotIn("Status is", result.out)

    def test_expected_pr_matches_the_reviewed_pull_even_when_the_head_is_shared(self):
        allowed = self.go([*ready_args(),"--expected-pr","50"])
        self.assertEqual(allowed.code,0,allowed.out+allowed.err)
        refused = self.go([*ready_args(),"--expected-pr","51"])
        self.refused(refused)
        self.assertIn("closing PR #50 differs from reviewed PR #51",refused.out)

    def test_both_wrong_names_both(self):
        result = self.go(ready_args(), plan=scenario(status="Todo", heads=(OTHER_HEAD,)))
        self.refused(result)
        self.assertIn("Todo", result.out)
        self.assertIn(OTHER_HEAD, result.out)

    def test_no_open_pr_two_open_prs_and_not_on_the_project_are_refused(self):
        for name, plan, word in (("no PR", scenario(heads=()), "no open PR"),
                                 ("two PRs", scenario(heads=(HEAD, OTHER_HEAD)), "#50"),
                                 ("not on project", scenario(on_project=False), "isn't on")):
            with self.subTest(name):
                result = self.go(ready_args(), plan=plan)
                self.refused(result)
                self.assertIn(word, result.out)
        two = self.go(ready_args(), plan=scenario(heads=(HEAD, OTHER_HEAD)))
        self.assertIn("#51", two.out)

    def test_an_item_on_another_owners_project_with_the_same_number_does_not_count(self):
        result = self.go(ready_args(), plan=scenario(decoy_number=NUMBER, decoy_owner="other-owner"))
        self.assertEqual((result.code, self.kinds(result)), (0, ["read", "comment", "mutation", "readback"]),
                         result.out + result.err)
        self.assertEqual(result.calls[2]["vars"]["item"], ITEM_ID)

    def test_a_truncated_list_of_closing_prs_is_exit_3_with_nothing_written(self):
        result = self.go(ready_args(), plan=scenario(total=5))
        self.assertEqual((result.code, self.kinds(result)), (3, ["read"]), result.out + result.err)
        self.assertIn("3 of 5 closing PRs", result.out)

    def test_an_unset_status_is_refused_naming_that(self):
        result = self.go(ready_args(), plan=scenario(status=None))
        self.refused(result)
        self.assertIn("no Status", result.out)

    def test_already_set_with_this_heads_marker_is_done_in_one_call(self):
        comment = "Ready at %s.\n%s" % (HEAD, marker_line())
        result = self.go(ready_args(), plan=scenario(status="Ready", comments=(comment,)))
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertEqual(self.kinds(result), ["read"])
        self.assertIn("already set", result.out)

    def test_already_set_without_the_marker_or_for_another_verdict_stays_exit_2(self):
        self.refused(self.go(ready_args(), plan=scenario(status="Ready")))
        other = marker_line("Not Ready")
        self.refused(self.go(ready_args(), plan=scenario(status="Not Ready", comments=(other,))))
        wrong_head = marker_line(head=OTHER_HEAD)
        self.refused(self.go(ready_args(), plan=scenario(status="Ready", comments=(wrong_head,))))

    def test_already_set_with_a_moved_head_is_refused(self):
        result = self.go(ready_args(), plan=scenario(status="Ready", heads=(OTHER_HEAD,), comments=(marker_line(),)))
        self.refused(result)


class TestComment(Case):
    """Criterion 4: the comment body, byte for byte, and the marker that a rerun finds."""

    def test_ready_comment_and_marker(self):
        result = self.go(ready_args())
        lines = self.posted(result).decode().split("\n")
        self.assertEqual(lines[0], "Ready at %s." % HEAD)
        self.assertRegex(lines[1], MARKER)
        self.assertEqual(MARKER.match(lines[1]).group(2), "Ready")
        self.assertEqual(len(lines), 2)
        call = result.calls[1]
        self.assertEqual(call["args"][:4], ["issue", "comment", str(ISSUE), "-R"])
        self.assertEqual(call["args"][4], SLUG)
        self.assertEqual(call["args"][5], "--body-file")

    def test_not_ready_posts_the_file_byte_for_byte_then_the_marker(self):
        odd = "\n  leading newline, trailing spaces   \nnon-ascii: café ✓ 日本\ttab no final newline".encode()
        result = self.go(not_ready_args(), plan=scenario("Not Ready"), files={"why.md": odd})
        body = self.posted(result)
        self.assertTrue(body.startswith(odd + b"\n<!-- review-verdict head=" + HEAD.encode()), body)
        self.assertRegex(body[len(odd) + 1:].decode(), MARKER)
        self.assertEqual(MARKER.match(body[len(odd) + 1:].decode()).group(2), "Not Ready")

    def test_the_marker_time_comes_from_now(self):
        module = load_script(self)
        import datetime
        fixed = datetime.datetime(2026, 5, 6, 7, 8, 9, tzinfo=datetime.timezone.utc)
        with unittest.mock.patch.object(module, "now", return_value=fixed):
            self.assertEqual(module.marker("Ready", HEAD), marker_line(at="2026-05-06T07:08:09Z"))

    def test_a_relative_file_resolves_from_the_cwd(self):
        tmp = tempfile.mkdtemp(prefix="set-verdict-cwd-")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.mkdir(os.path.join(tmp, "sub"))
        with open(os.path.join(tmp, "sub", "why.md"), "wb") as f:
            f.write(FINDINGS)
        result = self.go(not_ready_args("why.md"), plan=scenario("Not Ready"), cwd=os.path.join(tmp, "sub"))
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertTrue(self.posted(result).startswith(FINDINGS))

    def test_unusable_files_are_exit_1_with_no_call(self):
        cases = {"empty": b"", "blank": b" \n\t\n", "not utf-8": b"\xff\xfe findings",
                 "holds a marker": b"x\n" + marker_line("Ready").encode() + b"\n",
                 "holds a marker prefix mid-text": b"quoting <!-- review-verdict head=abc"}
        for name, data in cases.items():
            with self.subTest(name):
                result = self.go(not_ready_args(), files={"why.md": data})
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertEqual(result.calls, [])
                self.assertNotIn("Traceback", result.err)
                self.assertIn("usage:", result.err)
        missing = self.go(not_ready_args("nope.md"))
        self.assertEqual((missing.code, missing.calls), (1, []))
        self.assertNotIn("Traceback", missing.err)

    def test_a_rerun_with_the_marker_posts_no_second_comment(self):
        comment = "Ready at %s.\n%s" % (HEAD, marker_line())
        result = self.go(ready_args(), plan=scenario(comments=(comment,)))
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertEqual(self.kinds(result), ["read", "mutation", "readback"])

    def test_a_quoted_marker_mid_line_does_not_suppress_the_post(self):
        quote = "someone wrote: " + marker_line()
        result = self.go(ready_args(), plan=scenario(comments=(quote,)))
        self.assertEqual(self.kinds(result), ["read", "comment", "mutation", "readback"])

    def test_a_marker_for_another_verdict_or_head_does_not_suppress_the_post(self):
        for line in (marker_line("Not Ready"), marker_line(head=OTHER_HEAD)):
            with self.subTest(line):
                result = self.go(ready_args(), plan=scenario(comments=(line,)))
                self.assertIn("comment", self.kinds(result))


    def test_only_a_line_that_begins_with_the_whole_marker_start_suppresses_the_post(self):
        lines = {"a character before it": "/" + marker_line(), "a space before it": " " + marker_line(),
                 "no at= after the verdict": "<!-- review-verdict head=%s verdict=Ready -->" % HEAD,
                 "a longer verdict": "<!-- review-verdict head=%s verdict=Readyish at=2026-01-02T03:04:05Z -->" % HEAD}
        for name, line in lines.items():
            with self.subTest(name):
                result = self.go(ready_args(), plan=scenario(comments=(line,)))
                self.assertEqual(self.kinds(result), ["read", "comment", "mutation", "readback"])


class TestWriteAndReadBack(Case):
    """Criterion 5: comment, then Status, then the read-back; every failure leaves the marker and a finishing command."""

    def test_the_comment_comes_before_the_mutation_and_the_read_back_follows(self):
        result = self.go(ready_args())
        self.assertEqual(self.kinds(result), ["read", "comment", "mutation", "readback"])
        mutation = result.calls[2]
        self.assertEqual(mutation["vars"]["option"], "opt_Ready")
        self.assertEqual(mutation["vars"]["field"], FIELD_ID)
        self.assertEqual(mutation["vars"]["item"], ITEM_ID)
        self.assertEqual(mutation["vars"]["project"], PROJECT_ID)
        self.assertEqual(result.calls[3]["vars"]["item"], ITEM_ID)
        self.assertIn("updateProjectV2ItemFieldValue", " ".join(mutation["args"]))

    def test_a_read_back_that_differs_is_exit_3_with_the_finishing_command(self):
        plan = scenario()
        plan["readback"] = {"json": readback_json("Complete")}
        result = self.go(ready_args(), plan=plan)
        self.assertEqual(result.code, 3, result.out + result.err)
        self.assertIn("set-verdict %d Ready --head %s" % (ISSUE, HEAD), result.out)
        self.assertIn("Complete", result.out)

    def test_a_read_back_with_no_status_is_exit_3_with_the_finishing_command(self):
        plan = scenario()
        plan["readback"] = {"json": {"data": {"node": {"fieldValueByName": None}}}}
        result = self.go(ready_args(), plan=plan)
        self.assertEqual((result.code, self.kinds(result)), (3, ["read", "comment", "mutation", "readback"]),
                         result.out + result.err)
        self.assertIn("read back None; finish with: set-verdict %d Ready --head %s" % (ISSUE, HEAD), result.out)

    def test_state_json_lists_the_steps_done_in_order(self):
        result = self.go(ready_args())
        steps = json.loads(self.read_file(result, "state.json"))["steps"]
        self.assertEqual(steps, ["read", "comment file written", "comment posted", "status written", "read back"])

    def test_the_finishing_command_for_not_ready_names_the_comment_file(self):
        plan = scenario("Not Ready")
        plan["readback"] = {"json": readback_json("Complete")}
        result = self.go(not_ready_args(), plan=plan, files={"why.md": FINDINGS})
        self.assertEqual(result.code, 3)
        self.assertRegex(result.out, r"set-verdict %d 'Not Ready' --head %s --comment-file \S+why\.md" % (ISSUE, HEAD))

    def test_a_failed_comment_means_no_mutation(self):
        plan = scenario()
        plan["comment"] = {"stderr": "boom", "code": 1}
        result = self.go(ready_args(), plan=plan)
        self.assertEqual(result.code, 3)
        self.assertEqual(self.kinds(result), ["read", "comment"])

    def test_a_failed_mutation_is_exit_3_and_the_rerun_makes_three_calls(self):
        plan = scenario()
        plan["mutation"] = {"stderr": "boom", "code": 1}
        result = self.go(ready_args(), plan=plan)
        self.assertEqual(result.code, 3)
        self.assertEqual(self.kinds(result), ["read", "comment", "mutation"])
        marker = self.posted(result).decode().split("\n")[1]
        rerun = self.go(ready_args(), plan=scenario(comments=("Ready at x.\n" + marker,)))
        self.assertEqual(rerun.code, 0)
        self.assertEqual(self.kinds(rerun), ["read", "mutation", "readback"])

    def test_a_failed_read_back_call_is_exit_3(self):
        plan = scenario()
        plan["readback"] = {"stderr": "boom", "code": 1}
        result = self.go(ready_args(), plan=plan)
        self.assertEqual(result.code, 3)
        self.assertIn("set-verdict %d Ready --head %s" % (ISSUE, HEAD), result.out)


def load_module(case, path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_script(case):
    """set-verdict.py from a scratch copy, loaded by path in this process (for the patched now() and signals)."""
    tmp = tempfile.mkdtemp(prefix="set-verdict-load-")
    case.addCleanup(shutil.rmtree, tmp, True)
    command = copy_script(tmp)
    return load_module(case, command + ".py", "set_verdict_under_test")


class FakeGh:
    """A gh stand-in for status_write's importers: records the calls, answers from the queue."""

    def __init__(self, *answers):
        self.calls, self.answers = [], list(answers)

    def __call__(self, *args, parse=True, **keywords):
        self.calls.append(args)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class TestSharedWrite(Case):
    """Criterion 6: status_write.write_status writes only the status it is given, for any importer."""

    def setUp(self):
        self.module = load_module(self, MODULE, "status_write_under_test")
        self.field = {"id": FIELD_ID, "name": "Status", "options": options(["Complete", "Merged", "Not Ready"])}

    def test_an_importer_writes_merged_and_reads_it_back(self):
        gh = FakeGh(mutation_json(), readback_json("Merged"))
        self.assertEqual(self.module.write_status(gh, PROJECT_ID, ITEM_ID, self.field, "Merged"), "Merged")
        self.assertEqual(len(gh.calls), 2)
        joined = " ".join(gh.calls[0])
        self.assertIn("option=opt_Merged", joined)
        self.assertNotIn("opt_Complete", joined)
        self.assertNotIn("opt_Not Ready", joined)

    def test_a_differing_read_back_raises_mismatch_with_what_was_read(self):
        gh = FakeGh(mutation_json(), readback_json("Complete"))
        with self.assertRaises(self.module.Mismatch) as caught:
            self.module.write_status(gh, PROJECT_ID, ITEM_ID, self.field, "Merged")
        self.assertEqual(caught.exception.read, "Complete")

    def test_an_absent_option_is_a_failure_before_any_call(self):
        gh = FakeGh()
        with self.assertRaises(self.module.set_status.Failure):
            self.module.write_status(gh, PROJECT_ID, ITEM_ID, self.field, "Absent")
        self.assertEqual(gh.calls, [])
        with self.assertRaises(self.module.set_status.Failure):
            self.module.option_id(self.field, "absent")

    def test_an_option_is_found_by_its_whole_name(self):
        field = {"id": FIELD_ID, "name": "Status", "options": options(["Ready", "Not Ready"])}
        self.assertEqual(self.module.option_id(field, "Not Ready"), "opt_Not Ready")
        self.assertEqual(self.module.option_id(field, "Ready"), "opt_Ready")
        with self.assertRaises(self.module.set_status.Failure):
            self.module.option_id(field, "Ready Now")

    def test_the_status_policy_is_not_here(self):
        gh = FakeGh(mutation_json(), readback_json("Done"))
        field = {"id": FIELD_ID, "name": "Status", "options": options(["Done"])}
        self.assertEqual(self.module.write_status(gh, PROJECT_ID, ITEM_ID, field, "Done"), "Done")


class TestOptIn(Case):
    """Criterion 9: a project.json without this task's keys turns the script off with one line, exit 0."""

    def test_each_missing_key_prints_one_line_naming_it(self):
        full = fixture()
        without = {"codex.reviewer": {**full, "codex": {"role": "reviews"}},
                   "tracker": {k: v for k, v in full.items() if k != "tracker"},
                   "repository.slug": {k: v for k, v in full.items() if k != "repository"}}
        for key, project in without.items():
            with self.subTest(key):
                result = self.go([], project=project)
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertEqual(result.out.splitlines(),
                                 ["set-verdict: off: project.json has no %s, so set-verdict is off" % key])
                self.assertEqual(result.calls, [])

    def test_a_minimal_project_is_off_whatever_the_arguments(self):
        for args in ([], ["Done", "garbage"], ready_args()):
            result = self.go(args, project={})
            self.assertEqual(result.code, 0)
            self.assertIn("codex.reviewer", result.out)

    def test_a_wrong_shape_key_is_exit_1(self):
        for reviewer in (5, "", ["x"], "not-an-owner"):
            with self.subTest(reviewer):
                project = fixture()
                project["codex"]["reviewer"] = reviewer
                result = self.go(ready_args(), project=project)
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertEqual(result.calls, [])

    def test_unreadable_project_json_is_exit_1(self):
        self.assertEqual(self.go(ready_args(), project="{not json").code, 1)


class TestProjectValues(Case):
    """Criterion 8: every project value comes from project.json, none is written into the script."""

    def test_a_renamed_project_is_read_from_its_project_json(self):
        project = fixture(slug="other-org/other-repo", owner="other-owner", number=7, field="Stage", ok="Passed",
                          bad="Failed", complete="Finished", reviewer="other-reviewer")
        plan = scenario("Passed", status="Finished", field="Stage", owner="other-owner", number=7,
                        names=("Todo", "Finished", "Passed", "Failed", "Done"))
        result = self.go([str(ISSUE), "Passed", "--head", HEAD], plan=plan, project=project)
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertEqual(result.calls[0]["vars"]["owner"], "other-org")
        self.assertEqual(result.calls[0]["vars"]["name"], "other-repo")
        self.assertEqual(result.calls[0]["vars"]["projectNumber"], "7")
        self.assertEqual(result.calls[0]["vars"]["projectOwner"], "other-owner")
        self.assertEqual(result.calls[0]["vars"]["field"], "Stage")
        self.assertEqual(result.calls[1]["args"][4], "other-org/other-repo")
        self.assertEqual(self.posted(result).decode().split("\n")[0], "Passed at %s." % HEAD)
        self.assertEqual(self.go([str(ISSUE), "Ready", "--head", HEAD], plan=plan, project=project).code, 1)

    def test_no_project_value_is_a_literal_in_either_module(self):
        with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as f:
            real = json.load(f)
        values = {real["repository"]["slug"], real["repository"]["defaultBranch"], real["tracker"]["owner"],
                  real["tracker"]["statusField"], "Status", *(s["name"] for s in real["tracker"]["statuses"])}
        import ast
        for path in (SCRIPT, MODULE):
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            docstring = ast.get_docstring(tree, clean=False)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value != docstring:
                    for value in values:
                        self.assertNotIn(value, node.value.split("\n"), (path, node.value))
                        self.assertNotEqual(node.value, value, path)

    def test_no_portability_term_is_in_a_new_file(self):
        with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as f:
            terms = json.load(f)["portability"]["terms"]
        new = [WRAPPER, SCRIPT, MODULE, os.path.join(HERE, "run_set_verdict.py"), os.path.join(FAKE_DIR, "gh")]
        for path in new:
            with open(path, encoding="utf-8") as f:
                text = f.read().casefold()
            for term in terms:
                self.assertNotIn(term.casefold(), text, "%s holds the portability term %s" % (path, term))


class TestGhUse(Case):
    """Criterion 10: the call path, the batching, the rate limit and the call count."""

    SIGNALS = ("API rate limit exceeded for user", "You have exceeded a secondary rate limit", "abuse detection",
               "retry-after: 60", "HTTP 429: too many requests", "RATE_LIMITED")

    def test_most_calls_one_run_makes_is_four(self):
        result = self.go(ready_args())
        self.assertEqual(len(result.calls), 4)
        self.assertEqual(self.kinds(result), ["read", "comment", "mutation", "readback"])

    def test_the_counts_on_every_exit_path(self):
        comment = "Ready at %s.\n%s" % (HEAD, marker_line())
        mismatch = {**scenario(), "readback": {"json": readback_json("Complete")}}
        paths = {"done": (scenario(), 0, 4), "rerun with the marker": (scenario(comments=(comment,)), 0, 3),
                 "read-back differs": (mismatch, 3, 4),
                 "already set": (scenario(status="Ready", comments=(comment,)), 0, 1),
                 "wrong status": (scenario(status="Todo"), 2, 1), "wrong head": (scenario(heads=(OTHER_HEAD,)), 2, 1),
                 "no PR": (scenario(heads=()), 2, 1), "two PRs": (scenario(heads=(HEAD, OTHER_HEAD)), 2, 1),
                 "not on the project": (scenario(on_project=False), 2, 1)}
        for name, (plan, code, count) in paths.items():
            with self.subTest(name):
                result = self.go(ready_args(), plan=plan)
                self.assertEqual((result.code, len(result.calls)), (code, count), result.out)

    def test_the_read_is_one_aliased_query_and_a_project_listing_is_never_called(self):
        result = self.go(ready_args())
        query = next(a for a in result.calls[0]["args"] if a.startswith("query="))
        for word in ("projectItems", "closedByPullRequestsReferences", "comments", "repositoryOwner", "options"):
            self.assertIn(word, query)
        for call in result.calls:
            self.assertNotEqual(call["args"][0], "project")

    def test_a_project_call_fails_the_fake(self):
        done = subprocess.run([os.path.join(FAKE_DIR, "gh"), "project", "item-list", "1"], capture_output=True,
                              env={"FAKE_GH_LOG": os.devnull, "FAKE_GH_SCENARIO": os.devnull, "PATH": "/usr/bin"})
        self.assertEqual(done.returncode, 98)

    def test_neither_module_runs_a_process_or_a_project_listing(self):
        for path in (SCRIPT, MODULE):
            with open(path, encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("subprocess", text, path)
            self.assertNotIn("gh project", text, path)
            self.assertNotIn("os.system", text, path)
            self.assertNotIn("os.popen", text, path)

    def test_each_rate_limit_signal_is_exit_75_with_state_written(self):
        for signal_text in self.SIGNALS:
            with self.subTest(signal_text):
                plan = scenario()
                plan["read"] = {"stderr": signal_text, "code": 1}
                result = self.go(ready_args(), plan=plan)
                self.assertEqual(result.code, 75, result.out + result.err)
                self.assertTrue(os.path.exists(os.path.join(result.folder, "state.json")))
                self.assertIn(os.path.join(result.folder, "state.json"), result.out)
                self.assertIn("set-verdict %d Ready --head %s" % (ISSUE, HEAD), result.out)

    def test_a_rate_limit_on_each_later_call_is_exit_75_and_stops_the_calls_after_it(self):
        """The read is covered above; the comment, the mutation and the read-back each end a run the same way, with
        the state written, its path and the rerun command printed, and no call after the one that was limited."""
        order = ["read", "comment", "mutation", "readback"]
        for kind in order[1:]:
            for signal_text in self.SIGNALS:
                with self.subTest(kind=kind, signal=signal_text):
                    plan = scenario()
                    plan[kind] = {"stderr": signal_text, "code": 1}
                    result = self.go(ready_args(), plan=plan)
                    self.assertEqual(result.code, 75, result.out + result.err)
                    self.assertEqual(self.kinds(result), order[:order.index(kind) + 1])
                    state = os.path.join(result.folder, "state.json")
                    self.assertTrue(os.path.exists(state))
                    self.assertIn(state, result.out)
                    self.assertIn("set-verdict %d Ready --head %s" % (ISSUE, HEAD), result.out)

    def test_a_graphql_rate_limit_error_on_the_mutation_and_the_read_back_is_exit_75(self):
        errors = {"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]}
        for kind, calls in (("mutation", ["read", "comment", "mutation"]),
                            ("readback", ["read", "comment", "mutation", "readback"])):
            with self.subTest(kind):
                plan = scenario()
                plan[kind] = {"json": errors}
                result = self.go(ready_args(), plan=plan)
                self.assertEqual((result.code, self.kinds(result)), (75, calls), result.out + result.err)

    def test_a_graphql_rate_limit_error_is_exit_75(self):
        plan = scenario()
        plan["read"] = {"json": {"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]}}
        self.assertEqual(self.go(ready_args(), plan=plan).code, 75)

    def test_a_rate_limit_after_the_mutation_leaves_the_state_and_the_rerun_resumes(self):
        plan = scenario()
        plan["readback"] = {"stderr": "secondary rate limit", "code": 1}
        result = self.go(ready_args(), plan=plan)
        self.assertEqual(result.code, 75)
        state = json.loads(self.read_file(result, "state.json"))
        self.assertIn("status", " ".join(state["steps"]))
        rerun = self.go(ready_args(), plan=scenario(status="Ready", comments=(self.posted(result).decode(),)))
        self.assertEqual((rerun.code, self.kinds(rerun)), (0, ["read"]))

    def test_the_rate_limit_patterns_need_a_real_signal(self):
        module = load_module(self, MODULE, "status_write_patterns")
        for text in ("API rate limit exceeded", "RATE_LIMITED", "429", "Retry-After: 3"):
            with self.assertRaises(module.RateLimited, msg=text):
                module.call(FakeGh(module.set_status.Failure("gh api failed (exit 1): " + text)), "api")
        for text in ("boom", "HTTP 4290", "issue #1429 not found", "ratelimit"):
            with self.assertRaises(module.set_status.Failure, msg=text) as caught:
                module.call(FakeGh(module.set_status.Failure("gh api failed (exit 1): " + text)), "api")
            self.assertNotIsInstance(caught.exception, module.RateLimited, text)


class TestShortOutput(Case):
    """Criterion 11: at most 40 stdout lines, paths printed, large output in the log only."""

    def test_stdout_is_short_with_the_run_folder_paths(self):
        result = self.go(ready_args())
        self.assertLessEqual(len(result.out.splitlines()), 40)
        self.assertIn(result.folder, result.out)
        self.assertIn(os.path.join(result.folder, "gh.log"), result.out)
        self.assertIn(os.path.join(result.folder, "state.json"), result.out)
        self.assertTrue(result.folder.startswith(os.path.join(result.tmp, "tmpdir", "process", "set-verdict")))

    def test_large_gh_output_stays_in_the_log(self):
        plan = scenario()
        plan["comment"] = {"stdout": "https://example.invalid/c/1\n", "repeat": 5000}
        result = self.go(ready_args(), plan=plan)
        self.assertEqual(result.code, 0)
        self.assertLessEqual(len(result.out.splitlines()), 40)
        self.assertNotIn("large output line", result.out)
        self.assertIn(b"large output line 4999", self.read_file(result, "gh.log"))

    def test_a_refusal_with_many_problems_is_still_short(self):
        result = self.go(ready_args(), plan=scenario(status="Todo", heads=tuple("%040x" % i for i in range(60))))
        self.assertEqual(result.code, 2)
        self.assertLessEqual(len(result.out.splitlines()), 40)

    def test_the_cap_cuts_any_output_to_40_lines_of_300_characters(self):
        module = load_script(self)
        tmp = tempfile.mkdtemp(prefix="set-verdict-cap-")
        self.addCleanup(shutil.rmtree, tmp, True)
        with unittest.mock.patch.dict(os.environ, {"TMPDIR": tmp}):
            run = module.Run(module.Args(ISSUE, "Ready", HEAD, None, None))
        for number in range(200):
            run.say("line %d %s" % (number, "x" * 1000))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run.finish(0, "done", False)
        lines = out.getvalue().splitlines()
        self.assertLessEqual(len(lines), 40)
        self.assertLessEqual(max(len(line) for line in lines), 300)
        self.assertIn("more lines not shown", out.getvalue())
        self.assertIn(run.folder, out.getvalue())

    def test_json_prints_one_object_with_the_detail(self):
        result = self.go(ready_args(["--json"]))
        value = json.loads(result.out)
        self.assertEqual((value["issue"], value["verdict"], value["head"]), (ISSUE, "Ready", HEAD))
        self.assertEqual(value["read_back"], "Ready")
        self.assertEqual(value["gh_calls"], 4)
        refused = json.loads(self.go(ready_args(["--json"]), plan=scenario(status="Todo")).out)
        self.assertTrue(refused["problems"])


class TestExitCodes(Case):
    """Criterion 12: 0, 1, 2, 3, 75 and 130, each on its own case; no traceback anywhere."""

    def test_malformed_output_and_a_plain_error_are_exit_3(self):
        cases = {"not json": {"stdout": "<html>"}, "plain failure": {"stderr": "boom", "code": 1},
                 "errors key": {"json": {"errors": [{"type": "NOT_FOUND", "message": "nope"}]}},
                 "wrong shape": {"json": {"data": {}}}, "wrong type": {"json": {"data": {"repository": None}}},
                 "nodes not a list": {"json": {"data": {"repository": {"issue": {
                     "projectItems": {"nodes": 5}, "closedByPullRequestsReferences": {"totalCount": 0, "nodes": []},
                     "comments": {"nodes": []}}}, "board": {}}}}}
        for name, response in cases.items():
            with self.subTest(name):
                plan = scenario()
                plan["read"] = response
                result = self.go(ready_args(), plan=plan)
                self.assertEqual(result.code, 3, result.out + result.err)
                self.assertNotIn("Traceback", result.out + result.err)
                self.assertEqual(self.kinds(result), ["read"])

    def test_a_missing_status_option_is_exit_3(self):
        result = self.go(ready_args(), plan=scenario(names=("Todo", "Complete")))
        self.assertEqual(result.code, 3, result.out)
        self.assertEqual(self.kinds(result), ["read"])

    def test_a_signal_in_gh_ends_on_one_line_with_130(self):
        for name in ("SIGINT", "SIGTERM"):
            for kind in ("comment", "readback"):
                with self.subTest(name + " " + kind):
                    plan = scenario()
                    plan[kind] = {"signal": name}
                    result = self.go(ready_args(), plan=plan, timeout=20)
                    self.assertEqual(result.code, 130, result.out + result.err)
                    self.assertEqual(len(result.err.strip().splitlines()), 1, result.err)
                    self.assertNotIn("Traceback", result.err)
                    self.assertIn(name, result.err)
                    self.assertIn(os.path.join(result.folder, "state.json"), result.err)
                    self.assertFalse(os.path.exists(os.path.join(result.folder, "comment.md")))

    def test_the_state_records_a_write_that_already_happened(self):
        plan = scenario()
        plan["readback"] = {"signal": "SIGTERM"}
        result = self.go(ready_args(), plan=plan, timeout=20)
        state = json.loads(self.read_file(result, "state.json"))
        self.assertIn("status written", state["steps"])

    def interrupt_in_process(self, where, name, gone=False):
        """Send the signal from inside write_body (before or after it writes) with the handlers installed. With gone,
        the comment file is already removed when the signal lands, so the cleanup's unlink fails."""
        module = load_script(self)
        tmp = tempfile.mkdtemp(prefix="set-verdict-run-")
        self.addCleanup(shutil.rmtree, tmp, True)
        plan_file, log_file = os.path.join(tmp, "scenario.json"), os.path.join(tmp, "calls.jsonl")
        with open(plan_file, "w") as f:
            json.dump(scenario(), f)
        with open(log_file, "w"):
            pass
        bin_dir = os.path.join(tmp, "bin")
        os.mkdir(bin_dir)
        os.symlink(sys.executable, os.path.join(bin_dir, "python3"))
        env = {"PATH": os.pathsep.join([FAKE_DIR, bin_dir, "/usr/bin", "/bin"]), "TMPDIR": tmp,
               "FAKE_GH_SCENARIO": plan_file, "FAKE_GH_LOG": log_file}
        real = module.write_body

        def write_body(path, data):
            if where == "before":
                os.kill(os.getpid(), getattr(signal, name))
            real(path, data)
            if gone:
                os.unlink(path)
            if where == "after":
                os.kill(os.getpid(), getattr(signal, name))
        old = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
        err = io.StringIO()
        try:
            with unittest.mock.patch.dict(os.environ, env, clear=True), \
                    unittest.mock.patch.object(module, "write_body", write_body), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                module.install_interrupt()
                with self.assertRaises(SystemExit) as caught:
                    module.main(ready_args())
        finally:
            for number, handler in old.items():
                signal.signal(number, handler)
        self.assertEqual(caught.exception.code, 130)
        self.assertEqual(len(err.getvalue().strip().splitlines()), 1, err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        found = [os.path.join(d, n) for d, _, names in os.walk(tmp) for n in names if n == "comment.md"]
        self.assertEqual(found, [])
        with open(log_file) as f:
            self.assertEqual([json.loads(line)["kind"] for line in f if line.strip()], ["read"])

    def test_a_signal_during_and_right_after_the_comment_file_is_130_with_it_gone(self):
        for where in ("before", "after"):
            for name in ("SIGINT", "SIGTERM"):
                with self.subTest(where + " " + name):
                    self.interrupt_in_process(where, name)

    def test_an_interrupt_whose_comment_file_cannot_be_removed_is_still_130(self):
        for name in ("SIGINT", "SIGTERM"):
            with self.subTest(name):
                self.interrupt_in_process("after", name, gone=True)


class TestRunChecksWiring(unittest.TestCase):
    """Criterion 13: run-checks.sh discovers this runner's folder."""

    def test_run_checks_lists_the_codex_runner_folder(self):
        import ast
        with open(os.path.join(KIT, "run_checks.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        folders = next(node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
                       and any(getattr(t, "id", None) == "FOLDERS" for t in node.targets))
        found = [(e.elts[0].value, e.elts[1].value) for e in folders.elts
                 if isinstance(e.elts[1], ast.Constant)]
        self.assertIn(("codex", ".process/adapters/codex/scripts/tests"), found)

    def test_the_runner_runs_with_the_fake_first_and_never_reaches_a_host(self):
        self.assertTrue(os.access(os.path.join(FAKE_DIR, "gh"), os.X_OK))
        with open(os.path.join(FAKE_DIR, "gh"), encoding="utf-8") as f:
            text = f.read()
        for word in ("socket", "urllib", "http.client", "requests"):
            self.assertNotIn("import " + word, text)


class TestDocstring(unittest.TestCase):
    """Criterion 7: the module docstring is the one definition."""

    def setUp(self):
        import ast
        with open(SCRIPT, encoding="utf-8") as f:
            self.doc = ast.get_docstring(ast.parse(f.read()))

    def test_it_names_usage_inputs_lines_checks_and_every_exit_code(self):
        for word in ("Usage:", "--head", "--comment-file", "--json", "project.json", "codex.reviewer", "gh.log",
                     "state.json", "already set", "read-back", "run folder", "40 lines", "at most 4 gh calls"):
            self.assertIn(word, self.doc)
        for code in ("0", "1", "2", "3", "75", "130"):
            self.assertRegex(self.doc, r"(?m)^\s*%s\b" % code)

    def test_it_states_the_resume_rule_and_the_deviations(self):
        for word in ("marker", "more than one open", "Ready with"):
            self.assertIn(word, self.doc)


class TestRealProject(unittest.TestCase):
    """Criteria 8 and 15: the project's own project.json names the reviewer, the schema documents the key, and
    set-verdict reads the reviewer's statuses from it, all without reaching gh."""

    def real(self):
        with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as f:
            return json.load(f)

    def schema_codex(self):
        with open(os.path.join(ROOT, ".process", "project.schema.json"), encoding="utf-8") as f:
            return json.load(f)["properties"]["codex"]

    def test_the_schema_documents_an_optional_string_reviewer_and_project_json_passes_it(self):
        codex, schema = self.real()["codex"], self.schema_codex()
        self.assertEqual(codex["reviewer"], "codex-reviewer")
        self.assertIn(codex["reviewer"], self.real()["owners"])
        self.assertFalse(schema["additionalProperties"])
        reviewer = schema["properties"]["reviewer"]
        self.assertEqual(reviewer["type"], "string")
        self.assertTrue(reviewer["description"].strip())
        self.assertNotIn("reviewer", schema["required"])
        self.assertEqual(sorted(set(codex) - set(schema["properties"])), [])

    def test_set_verdict_reads_ready_and_not_ready_from_the_real_project_json(self):
        spec = importlib.util.spec_from_file_location("set_verdict_real", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with unittest.mock.patch.object(module.set_status, "gh", side_effect=AssertionError("reached gh")):
            config = module.read_config(os.path.join(ROOT, ".process", "project.json"))
        self.assertEqual(sorted(config.verdicts), ["Not Ready", "Ready"])


if __name__ == "__main__":
    unittest.main()
