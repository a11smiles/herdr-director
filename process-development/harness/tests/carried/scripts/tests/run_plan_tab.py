"""Tests for ../plan-tab (the Herdr plan tab in plan_tab.py, #2322). Each test builds a throwaway git repository in a
temporary folder, with its own .process/project.json and a hand-built plan record, and runs the script there through
its wrapper as a child process. `gh` is the fake in fake-gh-plan-review; HOME is a temporary folder holding the fake
`director-plan` from fake-director-plan, which logs each call's argv and can fail or be absent. No test reaches GitHub
or a real terminal. Each TestCase class covers one criterion, named in its docstring.

Usage: python3 -I -B run_plan_tab.py
"""
import ast
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.realpath(os.path.join(here, "..", "..", ".."))
SCRIPT = os.path.join(here, "..", "plan_tab.py")
WRAPPER = os.path.join(here, "..", "plan-tab")
FAKE_GH = os.path.join(here, "fake-gh-plan-review")
FAKE_DIRECTOR_PLAN = os.path.join(here, "fake-director-plan", "director-plan")
SKILL = os.path.join(ROOT, ".claude", "skills", "plan-tracking", "SKILL.md")
MIRROR = os.path.join(ROOT, ".github", "skills", "plan-tracking", "SKILL.md")
APPROVAL_SKILL = os.path.join(ROOT, ".claude", "skills", "plan-approval", "SKILL.md")
APPROVAL_MIRROR = os.path.join(ROOT, ".github", "skills", "plan-approval", "SKILL.md")
with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as _project:
    SLUG = json.load(_project)["repository"]["slug"]
NUMBER = 2322
REJECTED_PLAN = ("plan-tab: #2322 refused: no approved plan for issue 2322: missing step: "
                 "Codex approval (version 1 was rejected; revise the plan)\n")
BRANCH = "issue-2322-herdr-plan-tab-script"
TERMINAL = "term-1"
SKIP_LINE = "plan-tab: skipped: not in Herdr (HC_TERMINAL_ID is not set)\n"
NOT_SUBMITTED = "plan-tab: #2322 refused: the plan was not submitted in this terminal\n"
CHANGED = "plan-tab: #2322 refused: the approved plan changed since it was submitted; run submit again\n"
THREE = ("First step.", "Second step.", "Third step.")


class Result:
    def __init__(self, completed):
        self.code = completed.returncode
        self.out = completed.stdout
        self.err = completed.stderr


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "init.defaultBranch=trunk",
                    *args], cwd=cwd, check=True, capture_output=True, text=True)


def issue_body(criteria):
    lines = ["### Outcome", "", "Something.", "", "### Acceptance criteria", ""]
    lines += ["- [ ] %d. %s" % (k, text) for k, text in enumerate(criteria, 1)]
    lines += ["", "### Context", "", "- Branch: `%s`, from the newest open PR's head, else main" % BRANCH]
    return "\n".join(lines) + "\n"


def plan_record(criteria, approved=True, number=NUMBER, branch=BRANCH, text="# Plan\n", versions=1):
    """A record plan_review validates for issue `number` on `branch`: `versions` versions of the plan `text`, the
    earlier ones rejected and the last approved (rejected when `approved` is False), with the approval stored when
    approved."""
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()

    def review(result):
        return {"result": result, "reviewer": "codex", "reviewerVersion": "codex-cli 1", "at": "2026-11-25T00:00:00Z",
                "text": "VERDICT: %s" % result.upper()}

    results = ["rejected"] * (versions - 1) + ["approved" if approved else "rejected"]
    record = {"schema": 1, "issue": number, "branch": branch,
              "criteria": [{"number": k, "text": t} for k, t in enumerate(criteria, 1)],
              "versions": [{"version": k, "submittedAt": "2026-11-25T00:00:00Z", "sha256": sha, "text": text,
                            "reviews": [review(result)]} for k, result in enumerate(results, 1)], "approved": None}
    if approved:
        record["approved"] = {"version": versions, "sha256": sha, "at": "2026-11-25T00:00:00Z", "reviewer": "codex",
                              "reviewerVersion": "codex-cli 1"}
    return record


class Repository:
    """A synthetic repository with an approved plan record for issue 2322, the fake gh on PATH, the fake director-plan
    under a temporary HOME, and HC_TERMINAL_ID set to term-1 (Herdr)."""

    def __init__(self, test, criteria=THREE):
        self.test = test
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="plan-tab-test-"))
        test.addCleanup(shutil.rmtree, self.root, True)
        self.main = os.path.join(self.root, "main")
        os.makedirs(os.path.join(self.main, ".process"))
        with open(os.path.join(self.main, ".process", "project.json"), "w", encoding="utf-8") as f:
            json.dump({"repository": {"slug": SLUG}}, f)
        git(self.main, "init", "-q")
        git(self.main, "add", "-A")
        git(self.main, "commit", "-q", "-m", "start")
        self.home = os.path.join(self.root, "home")
        self.binary = os.path.join(self.home, ".config", "herdr-app", "director", "bin", "director-plan")
        os.makedirs(os.path.dirname(self.binary))
        shutil.copy(FAKE_DIRECTOR_PLAN, self.binary)
        self.calls_log = os.path.join(self.root, "director-plan.log")
        self.gh_log = os.path.join(self.root, "gh.log")
        self.issue_file = os.path.join(self.root, "issue.json")
        with open(self.issue_file, "w", encoding="utf-8") as f:
            json.dump({"title": "[tooling] Herdr plan tab", "body": issue_body(criteria)}, f)
        self.set_record(plan_record(criteria))
        self.env = {k: v for k, v in os.environ.items() if k not in ("HC_TERMINAL_ID", "OTHER_SESSION_ID")}
        # this interpreter's folder first, so `python3` is a real interpreter, not a shim that needs the real HOME
        self.env.update(PATH=os.pathsep.join((FAKE_GH, os.path.dirname(sys.executable), os.environ["PATH"])), HOME=self.home, FAKE_GH_ISSUE=self.issue_file,
                        FAKE_GH_LOG=self.gh_log, FAKE_GH_REPO=SLUG, FAKE_DIRECTOR_PLAN_LOG=self.calls_log,
                        HC_TERMINAL_ID=TERMINAL)

    def record_file(self):
        return os.path.join(self.main, ".process-records", "plans", BRANCH + ".json")

    def set_record(self, record):
        self.write_raw(json.dumps(record, indent=2, ensure_ascii=False) + "\n")

    def write_raw(self, text):
        os.makedirs(os.path.dirname(self.record_file()), exist_ok=True)
        with open(self.record_file(), "w", encoding="utf-8") as f:
            f.write(text)

    def record_hash(self):
        with open(self.record_file(), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def state_file(self, terminal=TERMINAL):
        return os.path.join(self.main, ".plans", "plan-tab", "terminal-%s.json" % terminal)

    def add_issue(self, number, criteria):
        """An approved record for a second issue, `number`: the fake gh answers it with the same body, whose Branch line
        names 2322, so its record is at the title's slug."""
        branch = "issue-%d-herdr-plan-tab" % number
        path = os.path.join(self.main, ".process-records", "plans", branch + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(plan_record(criteria, number=number, branch=branch), f, indent=2, ensure_ascii=False)

    def state_bytes(self):
        self.test.assertTrue(os.path.exists(self.state_file()), "no tab-state file")
        with open(self.state_file(), "rb") as f:
            return f.read()

    def state_bytes_if_any(self):
        """The tab-state file's bytes, or None when there is none (for a check made after the run's result)."""
        return self.state_bytes() if os.path.exists(self.state_file()) else None

    def state(self):
        self.test.assertTrue(os.path.exists(self.state_file()), "no tab-state file")
        with open(self.state_file(), encoding="utf-8") as f:
            return json.load(f)

    def calls(self):
        if not os.path.exists(self.calls_log):
            return []
        with open(self.calls_log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def forget_calls(self):
        if os.path.exists(self.calls_log):
            os.remove(self.calls_log)

    def run(self, *args, **env):
        environment = dict(self.env)
        for key, value in env.items():
            if value is None:
                environment.pop(key, None)
            else:
                environment[key] = value
        try:
            return Result(subprocess.run(["bash", WRAPPER, *args], cwd=self.main, capture_output=True, encoding="utf-8",
                                         errors="backslashreplace", timeout=60, env=environment))
        except subprocess.TimeoutExpired:
            raise AssertionError("plan-tab %s hung" % " ".join(args))

    def submit(self, **env):
        return self.run("submit", str(NUMBER), **env)

    def update(self, step, state, **env):
        return self.run("update", str(NUMBER), str(step), state, **env)

    def clear(self, **env):
        return self.run("clear", str(NUMBER), **env)


def text_of(test, path):
    test.assertTrue(os.path.exists(path), "%s does not exist" % path)
    with open(path, encoding="utf-8") as f:
        return f.read()


def flat(text):
    return " ".join(text.split())


def load_module(test):
    """plan_tab.py imported as a module; the test fails on an assertion while the file does not exist."""
    test.assertTrue(os.path.exists(SCRIPT), "%s does not exist" % SCRIPT)
    spec = importlib.util.spec_from_file_location("plan_tab_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def source_tree(test):
    return ast.parse(text_of(test, SCRIPT))


def functions(tree):
    return [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]


def inside(tree, name):
    """The ids of every node inside the function `name`."""
    found = set()
    for function in functions(tree):
        if function.name == name:
            found.update(id(node) for node in ast.walk(function))
    return found


class SkillNamesTheScript(unittest.TestCase):
    """Criterion 1: the plan-tracking skill names the one script and its three modes, agents never call director-plan
    directly, and plan-approval points to the skill."""

    def test_skill_names_one_script_and_three_modes(self):
        for path in (SKILL, MIRROR):
            text = flat(text_of(self, path))
            with self.subTest(path=os.path.relpath(path, ROOT)):
                self.assertIn("name: plan-tracking", text)
                for mode in (".process/scripts/plan-tab submit <n>", ".process/scripts/plan-tab update <n> <step> <state>",
                             ".process/scripts/plan-tab clear <n>"):
                    self.assertIn(mode, text)
                self.assertIn("Agents never call `director-plan` directly", text)

    def test_plan_approval_points_to_plan_tracking(self):
        for path in (APPROVAL_SKILL, APPROVAL_MIRROR):
            lines = text_of(self, path).rstrip("\n").splitlines()
            with self.subTest(path=os.path.relpath(path, ROOT)):
                gate = next(k for k, line in enumerate(lines) if line.startswith("7. "))
                after = [line for line in lines[gate + 1:] if "plan-tracking" in line]
                self.assertEqual(1, len(after), lines[gate + 1:])
                self.assertIn("[plan-tracking](../plan-tracking/SKILL.md)", after[0])

    def test_no_other_skill_names_director_plan(self):
        allowed = {SKILL, MIRROR}
        for path in allowed:  # the one skill that may name it exists, and does
            self.assertIn("director-plan", text_of(self, path))
        for skills in (os.path.join(ROOT, ".claude", "skills"), os.path.join(ROOT, ".github", "skills")):
            for name in sorted(os.listdir(skills)):
                path = os.path.join(skills, name, "SKILL.md")
                if path in allowed or not os.path.exists(path):
                    continue
                with self.subTest(path=os.path.relpath(path, ROOT)):
                    self.assertNotIn("director-plan", text_of(self, path))


class SubmitSendsEveryStep(unittest.TestCase):
    """Criterion 2: in Herdr, submit sends every step through ~/.config/herdr-app/director/bin/director-plan and
    prints one fixed-format line."""

    def test_submit_sends_every_step_and_prints_one_line(self):
        repo = Repository(self)
        result = repo.submit()
        self.assertEqual((0, "plan-tab: #2322 submitted 3 steps\n", ""), (result.code, result.out, result.err))
        self.assertEqual([["clear"], ["step", "1", "idle", "First step."], ["step", "2", "idle", "Second step."],
                          ["step", "3", "idle", "Third step."]], repo.calls())

    def test_the_executable_is_director_plan_under_home(self):
        repo = Repository(self)
        os.remove(repo.binary)
        with open(repo.binary, "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env python3\nimport json, os, sys\n"
                    "open(os.environ['FAKE_DIRECTOR_PLAN_LOG'], 'a').write(json.dumps([sys.argv[0]]) + '\\n')\n")
        os.chmod(repo.binary, 0o755)
        self.assertEqual(0, repo.submit().code)
        self.assertEqual({repo.binary}, {call[0] for call in repo.calls()})


class SubmitStepsMatchTheRecord(unittest.TestCase):
    """Criterion 3: step N is the record's Nth criterion, its title the criterion's text exactly, every step idle."""

    def test_step_numbers_and_titles_match_the_record_byte_for_byte(self):
        texts = ("Use `director-plan` and \"quotes\" and 'single'.", "Two  spaces,\ta tab and café déjà vu.",
                 "Given A, when B, then C; 日本語.")
        repo = Repository(self, texts)
        self.assertEqual(0, repo.submit().code)
        self.assertEqual([["step", str(k), "idle", text] for k, text in enumerate(texts, 1)], repo.calls()[1:])

    def test_every_step_starts_idle(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        self.assertEqual(["idle"] * 3, [call[2] for call in repo.calls()[1:]])
        self.assertEqual([{"state": "pending", "before": "pending"}] * 3, repo.state()["steps"])


class UpdateChangesOneStep(unittest.TestCase):
    """Criterion 4: update sends only that step, mapping pending, in progress and done to idle, working and done, and
    prints the old and new state; with no tab state for this terminal it is refused."""

    def submitted(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        repo.forget_calls()
        return repo

    def test_update_calls_director_plan_for_that_step_only(self):
        repo = self.submitted()
        self.assertEqual(0, repo.update(2, "in progress").code)
        self.assertEqual([["step", "2", "working", "Second step."]], repo.calls())

    def test_result_line_shows_old_and_new_state(self):
        repo = self.submitted()
        first = repo.update(1, "in progress")
        self.assertEqual((0, "plan-tab: #2322 step 1: pending -> in progress\n", ""), (first.code, first.out, first.err))
        second = repo.update(1, "done")
        self.assertEqual((0, "plan-tab: #2322 step 1: in progress -> done\n"), (second.code, second.out))

    def test_each_state_word_maps_to_its_director_plan_state(self):
        repo = self.submitted()
        for word, state in (("in progress", "working"), ("done", "done"), ("pending", "idle")):
            with self.subTest(word=word):
                repo.forget_calls()
                self.assertEqual(0, repo.update(3, word).code)
                self.assertEqual([["step", "3", state, "Third step."]], repo.calls())

    def test_other_steps_stay_as_they_were(self):
        repo = self.submitted()
        self.assertEqual(0, repo.update(2, "done").code)
        self.assertEqual([{"state": "pending", "before": "pending"}, {"state": "done", "before": "pending"},
                          {"state": "pending", "before": "pending"}], repo.state()["steps"])

    def test_update_with_no_tab_state_is_refused_and_calls_nothing(self):
        repo = Repository(self)
        result = repo.update(1, "done")
        self.assertEqual((2, "", NOT_SUBMITTED), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())

    def test_update_after_a_revision_that_was_not_resubmitted_is_refused(self):
        repo = self.submitted()
        for criteria in (THREE + ("Fourth step.",), THREE[:2]):
            with self.subTest(steps=len(criteria)):
                repo.set_record(plan_record(criteria))
                result = repo.update(1, "done")
                self.assertEqual((2, "", CHANGED), (result.code, result.out, result.err))
                self.assertEqual([], repo.calls())

    def test_update_from_another_terminal_is_refused(self):
        repo = self.submitted()
        result = repo.update(1, "done", HC_TERMINAL_ID="term-2")
        self.assertEqual((2, "", NOT_SUBMITTED), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())


class OneSubmissionPerTerminal(unittest.TestCase):
    """Criterion 4, Copilot comment 4702951340: a clear wipes the terminal's whole plan, so the tab state is one file
    per terminal naming its issue; an update or clear for an issue another submit displaced is refused."""

    def two_submits(self):
        repo = Repository(self)
        repo.add_issue(2323, ("B first.", "B second."))
        self.assertEqual(0, repo.submit().code)
        self.assertEqual(0, repo.update(1, "done").code)
        other = repo.run("submit", "2323")
        self.assertEqual((0, "plan-tab: #2323 submitted 2 steps\n"), (other.code, other.out), other.err)
        repo.forget_calls()
        return repo

    def test_tab_state_is_one_file_per_terminal_naming_its_issue(self):
        repo = self.two_submits()
        self.assertEqual(["terminal-term-1.json"], os.listdir(os.path.join(repo.main, ".plans", "plan-tab")))
        self.assertEqual(2323, repo.state()["issue"])
        self.assertEqual([{"state": "pending", "before": "pending"}] * 2, repo.state()["steps"])

    def test_update_of_a_displaced_submission_is_refused_and_calls_nothing(self):
        repo = self.two_submits()
        before = repo.state_bytes_if_any()
        result = repo.update(1, "done")
        self.assertEqual((2, "", NOT_SUBMITTED), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())
        self.assertEqual(before, repo.state_bytes())

    def test_clear_of_a_displaced_submission_is_refused_and_leaves_the_other_state(self):
        repo = self.two_submits()
        before = repo.state_bytes_if_any()
        result = repo.clear()
        self.assertEqual((2, "", NOT_SUBMITTED), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())
        self.assertEqual(before, repo.state_bytes())

    def test_the_current_submission_still_updates_and_clears(self):
        repo = self.two_submits()
        result = repo.run("update", "2323", "2", "done")
        self.assertEqual((0, "plan-tab: #2323 step 2: pending -> done\n"), (result.code, result.out))
        cleared = repo.run("clear", "2323")
        self.assertEqual((0, "plan-tab: #2323 cleared\n"), (cleared.code, cleared.out))
        self.assertEqual([["step", "2", "done", "B second."], ["clear"]], repo.calls())


class SameApprovedPlan(unittest.TestCase):
    """Criterion 4, Copilot comment 4702951368: the tab state holds the approval identity and every title, and an
    update refuses when the current approved record differs from the one submitted."""

    def submitted_one_step(self):
        repo = Repository(self, ("Only step.",))
        self.assertEqual(0, repo.submit().code)
        self.assertEqual(0, repo.update(1, "done").code)
        repo.forget_calls()
        return repo

    def assertRefusedChanged(self, repo):
        before = repo.state_bytes_if_any()
        result = repo.update(1, "done")
        self.assertEqual((2, "", CHANGED), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())
        self.assertEqual(before, repo.state_bytes())

    def test_tab_state_holds_the_approval_identity_and_titles(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        self.assertEqual({"sha256": hashlib.sha256(b"# Plan\n").hexdigest(), "version": 1}, repo.state()["approved"])
        self.assertEqual(list(THREE), repo.state()["titles"])

    def test_same_length_revision_with_a_changed_title_is_refused(self):
        repo = self.submitted_one_step()
        repo.set_record(plan_record(("Changed step.",)))
        self.assertRefusedChanged(repo)

    def test_revision_with_the_same_titles_and_a_new_approved_text_is_refused(self):
        repo = self.submitted_one_step()
        repo.set_record(plan_record(("Only step.",), text="# Plan, revised\n"))
        self.assertRefusedChanged(repo)

    def test_revision_with_the_same_titles_and_text_and_a_new_approved_version_is_refused(self):
        repo = self.submitted_one_step()
        repo.set_record(plan_record(("Only step.",), versions=2))
        self.assertRefusedChanged(repo)

    def test_resubmit_after_the_revision_accepts_updates_again(self):
        repo = self.submitted_one_step()
        repo.set_record(plan_record(("Changed step.",), versions=2))
        self.assertEqual(0, repo.submit().code)
        repo.forget_calls()
        result = repo.update(1, "done")
        self.assertEqual((0, "plan-tab: #2322 step 1: pending -> done\n"), (result.code, result.out))
        self.assertEqual([["step", "1", "done", "Changed step."]], repo.calls())


class Refusals(unittest.TestCase):
    """Criterion 5: an unknown state, a step not in the record, or a missing, unreadable, malformed or unapproved
    record is refused naming the problem, with director-plan never called."""

    def assertRefused(self, repo, result, line, code=2):
        self.assertEqual((code, "", line), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())

    def submitted(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        repo.forget_calls()
        return repo

    def test_unknown_state_names_it_and_the_three_allowed(self):
        repo = self.submitted()
        before = repo.state_bytes()
        self.assertRefused(repo, repo.update(1, "started"),
                           "plan-tab: #2322 refused: unknown state 'started'; use pending, in progress or done\n")
        self.assertEqual(before, repo.state_bytes())

    def test_step_beyond_the_record_is_refused(self):
        repo = self.submitted()
        for step in ("4", "0", "abc", "-1"):
            with self.subTest(step=step):
                self.assertRefused(repo, repo.update(step, "done"),
                                   "plan-tab: #2322 refused: step %s is not in the plan record (steps 1 to 3)\n" % step)
        self.assertEqual(0, repo.update(3, "done").code)  # the boundary: the last step is in the plan

    def test_missing_record_is_refused(self):
        repo = self.submitted()
        os.remove(repo.record_file())
        for result in (repo.submit(), repo.update(1, "done")):
            self.assertRefused(repo, result, "plan-tab: #2322 refused: no record at %s\n" % repo.record_file())

    def test_unreadable_record_is_refused(self):
        repo = self.submitted()
        repo.write_raw("{not json")
        for result in (repo.submit(), repo.update(1, "done")):
            self.assertEqual((2, ""), (result.code, result.out))
            self.assertTrue(result.err.startswith("plan-tab: #2322 refused: can't read the record %s: "
                                                  % repo.record_file()), result.err)
            self.assertEqual([], repo.calls())

    def test_malformed_record_is_refused(self):
        repo = self.submitted()
        repo.set_record({"issue": NUMBER, "branch": BRANCH})
        for result in (repo.submit(), repo.update(1, "done")):
            self.assertRefused(repo, result, "plan-tab: #2322 refused: the record %s is malformed: "
                               "not the expected shape\n" % repo.record_file())

    def test_unapproved_record_is_refused_with_the_gate_cause(self):
        repo = self.submitted()
        repo.set_record(plan_record(THREE, approved=False))
        for result in (repo.submit(), repo.update(1, "done")):
            self.assertRefused(repo, result, REJECTED_PLAN)

    def test_wrong_arguments_are_a_usage_error(self):
        repo = Repository(self)
        for args in ((), ("submit",), ("submit", "2322", "x"), ("update", "2322", "1"), ("clear", "x"), ("other", "2322")):
            with self.subTest(args=args):
                result = repo.run(*args)
                self.assertEqual((1, ""), (result.code, result.out))
                self.assertTrue(result.err.startswith("usage: plan-tab "), result.err)
        self.assertEqual([], repo.calls())


class ResubmitAfterRevision(unittest.TestCase):
    """Criterion 6: submit clears first and resubmits every step, so a revision with fewer steps leaves none stale;
    clear mode sends only clear and removes the tab state."""

    def test_revision_with_fewer_steps_clears_first_and_sends_only_the_new_steps(self):
        repo = Repository(self, ("A.", "B.", "C.", "D."))
        self.assertEqual(0, repo.submit().code)
        self.assertEqual(0, repo.update(4, "done").code)
        repo.forget_calls()
        repo.set_record(plan_record(("New A.", "New B.")))
        result = repo.submit()
        self.assertEqual((0, "plan-tab: #2322 submitted 2 steps\n"), (result.code, result.out))
        self.assertEqual([["clear"], ["step", "1", "idle", "New A."], ["step", "2", "idle", "New B."]], repo.calls())
        self.assertEqual([{"state": "pending", "before": "pending"}] * 2, repo.state()["steps"])

    def test_clear_is_the_first_call(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        self.assertEqual(["clear"], repo.calls()[0])
        self.assertEqual(1, repo.calls().count(["clear"]))


class ClearMode(unittest.TestCase):
    """Criteria 5, 6 and 12 for clear mode: it sends only `clear`, removes the tab state and prints one line; a bad
    record or no tab state is refused with nothing called."""

    def submitted(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        repo.forget_calls()
        return repo

    def test_clear_calls_only_clear_and_removes_the_state_file(self):
        repo = self.submitted()
        self.assertEqual(0, repo.clear().code)
        self.assertEqual([["clear"]], repo.calls())
        self.assertFalse(os.path.exists(repo.state_file()))

    def test_clear_prints_the_cleared_line(self):
        result = self.submitted().clear()
        self.assertEqual((0, "plan-tab: #2322 cleared\n", ""), (result.code, result.out, result.err))

    def test_clear_mode_calls_only_clear(self):
        repo = self.submitted()
        repo.clear()
        self.assertEqual({"clear"}, {call[0] for call in repo.calls()})

    def test_clear_refuses_a_bad_record_and_calls_nothing(self):
        repo = self.submitted()
        repo.set_record(plan_record(THREE, approved=False))
        result = repo.clear()
        self.assertEqual((2, "", REJECTED_PLAN),
                         (result.code, result.out, result.err))
        os.remove(repo.record_file())
        result = repo.clear()
        self.assertEqual((2, "plan-tab: #2322 refused: no record at %s\n" % repo.record_file()), (result.code, result.err))
        self.assertEqual([], repo.calls())
        self.assertTrue(os.path.exists(repo.state_file()))

    def test_clear_with_no_tab_state_is_refused(self):
        repo = Repository(self)
        result = repo.clear()
        self.assertEqual((2, "", NOT_SUBMITTED), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())


class Idempotence(unittest.TestCase):
    """Criterion 7: the same submit or update run twice ends in the same tab state with the same line."""

    def submitted(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        repo.forget_calls()
        return repo

    def test_update_twice_prints_the_same_line_and_calls_nothing_the_second_time(self):
        repo = self.submitted()
        first = repo.update(2, "in progress")
        repo.forget_calls()
        second = repo.update(2, "in progress")
        self.assertEqual((0, "plan-tab: #2322 step 2: pending -> in progress\n"), (first.code, first.out))
        self.assertEqual((first.code, first.out, first.err), (second.code, second.out, second.err))
        self.assertEqual([], repo.calls())

    def test_update_to_pending_right_after_submit_prints_pending_to_pending_on_both_runs_and_calls_nothing(self):
        repo = self.submitted()
        for _ in range(2):
            result = repo.update(1, "pending")
            self.assertEqual((0, "plan-tab: #2322 step 1: pending -> pending\n", ""), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())

    def test_tab_state_file_is_identical_after_the_repeat(self):
        repo = self.submitted()
        self.assertEqual(0, repo.update(3, "done").code)
        before = repo.state_bytes()
        self.assertEqual(0, repo.update(3, "done").code)
        self.assertEqual(before, repo.state_bytes())

    def test_submit_twice_sends_the_same_calls_and_prints_the_same_line(self):
        repo = Repository(self)
        first = repo.submit()
        first_calls, first_state = repo.calls(), repo.state_bytes()
        repo.forget_calls()
        second = repo.submit()
        self.assertEqual((0, "plan-tab: #2322 submitted 3 steps\n"), (first.code, first.out))
        self.assertEqual((first.code, first.out, first.err), (second.code, second.out, second.err))
        self.assertEqual(first_calls, repo.calls())
        self.assertEqual(first_state, repo.state_bytes())


class SkipsOutsideHerdr(unittest.TestCase):
    """Criterion 8: without HC_TERMINAL_ID every mode exits 0 doing nothing and prints the skip line."""

    MODES = (("submit", "2322"), ("update", "2322", "1", "done"), ("clear", "2322"))

    def assertSkipped(self, repo, result):
        self.assertEqual((0, SKIP_LINE, ""), (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())
        self.assertFalse(os.path.exists(os.path.join(repo.main, ".plans", "plan-tab")))
        self.assertFalse(os.path.exists(repo.gh_log))

    def test_each_mode_skips_with_an_unrelated_session_id(self):
        repo = Repository(self)
        for args in self.MODES:
            with self.subTest(args=args):
                self.assertSkipped(repo, repo.run(*args, HC_TERMINAL_ID=None, OTHER_SESSION_ID="other-1"))

    def test_each_mode_skips_in_a_plain_terminal(self):
        repo = Repository(self)
        for args in self.MODES:
            with self.subTest(args=args):
                self.assertSkipped(repo, repo.run(*args, HC_TERMINAL_ID=None))

    def test_skip_needs_no_record_or_gh(self):
        repo = Repository(self)
        os.remove(repo.record_file())
        for args in self.MODES + (("update", "x"), ("submit",)):
            with self.subTest(args=args):
                self.assertSkipped(repo, repo.run(*args, HC_TERMINAL_ID=None, FAKE_GH_FAIL="gh must not run"))

    def test_empty_hc_terminal_id_skips(self):
        repo = Repository(self)
        for args in self.MODES:
            with self.subTest(args=args):
                self.assertSkipped(repo, repo.run(*args, HC_TERMINAL_ID="", OTHER_SESSION_ID="other-1"))

    def test_record_is_byte_identical_after_the_skip(self):
        repo = Repository(self)
        before = repo.record_hash()
        for args in self.MODES:
            self.assertEqual(SKIP_LINE, repo.run(*args, HC_TERMINAL_ID=None).out)
        self.assertEqual(before, repo.record_hash())


class SkillSaysThePlanIsStillFollowed(unittest.TestCase):
    """Criterion 8's last clause: the skill says the skip is expected and the plan is still created, approved and
    followed; plan-tab is never a gate; submit and update run from the same terminal."""

    def texts(self):
        return [(os.path.relpath(path, ROOT), flat(text_of(self, path))) for path in (SKILL, MIRROR)]

    def test_skill_says_skip_is_expected_and_the_plan_is_still_created_approved_and_followed(self):
        for path, text in self.texts():
            with self.subTest(path=path):
                self.assertIn("`%s` is expected" % SKIP_LINE.strip(), text)
                self.assertIn("the plan is still created, approved through `plan-review` and followed", text)

    def test_skill_says_plan_tab_is_never_a_gate_and_never_touches_the_record(self):
        for path, text in self.texts():
            with self.subTest(path=path):
                self.assertIn("`plan-tab` is never a gate", text)
                self.assertIn("never touches the plan record", text)

    def test_skill_says_submit_and_update_run_from_the_same_terminal(self):
        for path, text in self.texts():
            with self.subTest(path=path):
                self.assertIn("Run submit and every update from the same agent terminal", text)
                self.assertIn("after `plan-review gate <n>` exits 0", text)


class EnvironmentDetection(unittest.TestCase):
    """Criterion 9: herdr_terminal is the one function that reads the environment, and gives the same answer on every
    run for the four combinations of HC_TERMINAL_ID and an unrelated session variable."""

    def test_all_four_combinations(self):
        module = load_module(self)
        table = (({"HC_TERMINAL_ID": "t-9", "OTHER_SESSION_ID": "other-1"}, "t-9"), ({"HC_TERMINAL_ID": "t-9"}, "t-9"),
                 ({"OTHER_SESSION_ID": "other-1"}, None), ({}, None))
        for environ, expected in table:
            with self.subTest(environ=environ):
                self.assertEqual([expected] * 3, [module.herdr_terminal(dict(environ)) for _ in range(3)])

    def test_empty_hc_terminal_id_is_none(self):
        module = load_module(self)
        self.assertIsNone(module.herdr_terminal({"HC_TERMINAL_ID": ""}))
        self.assertIsNone(module.herdr_terminal({"HC_TERMINAL_ID": "", "OTHER_SESSION_ID": "other-1"}))

    def test_environment_is_read_in_one_function(self):
        tree = source_tree(self)
        detection = inside(tree, "herdr_terminal")
        self.assertTrue(detection, "no herdr_terminal function")
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value == "HC_TERMINAL_ID":
                self.assertIn(id(node), detection, "%s read outside herdr_terminal" % node.value)
            if id(node) in detection and isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute):
                if isinstance(node.func.value,ast.Name) and node.func.value.id=="environ":
                    self.assertEqual(ast.unparse(node),'environ.get(\'HC_TERMINAL_ID\')')
            if isinstance(node, ast.ImportFrom) and node.module == "os":
                self.fail("names are imported from os: %s" % [alias.name for alias in node.names])
            if isinstance(node, ast.Name) and node.id == "environ":
                self.assertIn(id(node), detection, "a name environ is used outside herdr_terminal")
            if isinstance(node, ast.Attribute) and node.attr == "getenv":
                self.fail("os.getenv is used")
        environs = [node for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "environ"]
        self.assertEqual(1, len(environs), "os.environ is used %d times" % len(environs))
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                 and node.func.id == "herdr_terminal" and node.args and node.args[0] is environs[0]]
        self.assertEqual(1, len(calls), "os.environ is not only the argument passed to herdr_terminal")
        self.assertIn(id(calls[0]), inside(tree, "main"))


class DirectorPlanFailures(unittest.TestCase):
    """Criterion 10: a director-plan call that fails or is missing is reported with its step and error and exit 3;
    the plan record is never changed."""

    def test_failing_step_reports_the_step_and_error_with_exit_3(self):
        repo = Repository(self)
        result = repo.submit(FAKE_DIRECTOR_PLAN_FAIL="step 2")
        self.assertEqual((3, "", "plan-tab: #2322 failed at step 2: director-plan exited 1: fake director-plan failed "
                                 "at step 2\n"), (result.code, result.out, result.err))
        self.assertEqual([["clear"], ["step", "1", "idle", "First step."], ["step", "2", "idle", "Second step."]],
                         repo.calls())
        self.assertFalse(os.path.exists(repo.state_file()))

    def test_failing_clear_reports_clear(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        for result in (repo.submit(FAKE_DIRECTOR_PLAN_FAIL="clear"), repo.clear(FAKE_DIRECTOR_PLAN_FAIL="clear")):
            self.assertEqual((3, "", "plan-tab: #2322 failed at clear: director-plan exited 1: fake director-plan failed "
                                     "at clear\n"), (result.code, result.out, result.err))

    def test_missing_binary_reports_the_failure_with_exit_3(self):
        repo = Repository(self)
        os.remove(repo.binary)
        result = repo.submit()
        self.assertEqual((3, ""), (result.code, result.out))
        self.assertTrue(result.err.startswith("plan-tab: #2322 failed at clear: "), result.err)
        self.assertIn(repo.binary, result.err)
        self.assertEqual(1, len(result.err.splitlines()))

    def test_failing_clear_leaves_the_tab_state_file_as_it_was(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        self.assertEqual(0, repo.update(1, "done").code)
        before = repo.state_bytes()
        self.assertEqual(3, repo.submit(FAKE_DIRECTOR_PLAN_FAIL="clear").code)
        self.assertEqual(before, repo.state_bytes())
        self.assertEqual(3, repo.clear(FAKE_DIRECTOR_PLAN_FAIL="clear").code)
        self.assertEqual(before, repo.state_bytes())

    def test_resubmit_failing_after_clear_removes_the_tab_state_and_refuses_later_updates(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        self.assertEqual(0, repo.update(3, "done").code)
        result = repo.submit(FAKE_DIRECTOR_PLAN_FAIL="step 2")
        self.assertEqual(3, result.code)
        self.assertIn("failed at step 2: ", result.err)
        self.assertFalse(os.path.exists(repo.state_file()))
        repo.forget_calls()
        refused = repo.update(3, "done")
        self.assertEqual((2, "", NOT_SUBMITTED), (refused.code, refused.out, refused.err))
        self.assertEqual([], repo.calls())

    def test_failure_in_update_leaves_the_state_unchanged(self):
        repo = Repository(self)
        self.assertEqual(0, repo.submit().code)
        before = repo.state_bytes()
        result = repo.update(2, "done", FAKE_DIRECTOR_PLAN_FAIL="step 2")
        self.assertEqual((3, "", "plan-tab: #2322 failed at step 2: director-plan exited 1: fake director-plan failed "
                                 "at step 2\n"), (result.code, result.out, result.err))
        self.assertEqual(before, repo.state_bytes())

    def test_plan_record_is_byte_identical_after_every_run(self):
        repo = Repository(self)
        before = repo.record_hash()
        codes = [repo.submit().code, repo.update(1, "in progress").code, repo.update(1, "started").code,
                 repo.update(1, "done", HC_TERMINAL_ID=None).code,
                 repo.update(2, "done", FAKE_DIRECTOR_PLAN_FAIL="step 2").code, repo.clear().code]
        self.assertEqual([0, 0, 2, 0, 3, 0], codes)  # success, refusal, skip and failure each ran
        self.assertEqual(before, repo.record_hash())


class EmptyPlan(unittest.TestCase):
    """Criterion 11: a plan with no steps sends nothing and says so."""

    def test_no_steps_sends_nothing_and_says_so(self):
        repo = Repository(self, ())
        result = repo.submit()
        self.assertEqual((0, "plan-tab: #2322 nothing sent: the plan has no steps\n", ""),
                         (result.code, result.out, result.err))
        self.assertEqual([], repo.calls())
        self.assertFalse(os.path.exists(repo.state_file()))


class OnlyDocumentedCalls(unittest.TestCase):
    """Criterion 12: only director-plan's `step` and `clear` are called, through one call site with an argv list and no
    shell, and no herdr TUI or private interface."""

    def test_source_names_no_herdr_tui_or_private_interface(self):
        source = text_of(self, SCRIPT)
        tree = ast.parse(source)
        runner = inside(tree, "run_director_plan")
        self.assertTrue(runner, "no run_director_plan function")
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                self.fail("a shell= argument is passed")
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os" \
                    and node.attr in ("system", "popen", "execv", "execvp", "spawnv"):
                self.fail("os.%s is used" % node.attr)
            if isinstance(node, ast.Name) and node.id == "subprocess" and not isinstance(node.ctx, ast.Store):
                self.assertIn(id(node), runner, "subprocess is used outside run_director_plan")
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.split()[:1] == ["herdr"]:
                self.fail("a herdr command is named: %r" % node.value)
        lines = [line for line in source.splitlines() if "herdr-app" in line]
        self.assertEqual(1, len(lines), lines)
        self.assertTrue(lines[0].startswith('DIRECTOR_PLAN = os.path.expanduser("~/.config/herdr-app/director/bin/'
                                            'director-plan")'), lines[0])

    def test_every_logged_call_is_step_or_clear(self):
        repo = Repository(self)
        repo.submit()
        repo.update(1, "in progress")
        repo.update(2, "done")
        repo.update(1, "pending")
        self.assertEqual(7, len(repo.calls()))
        self.assertEqual({"step", "clear"}, {call[0] for call in repo.calls()})
        for call in repo.calls():
            self.assertEqual(1 if call[0] == "clear" else 4, len(call), call)


if __name__ == "__main__":
    unittest.main()
