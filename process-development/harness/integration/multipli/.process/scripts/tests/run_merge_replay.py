"""Tests for ../merge-replay.py, the train's replay of the merges that landed on main (#2305). Each test builds a fake
repository in a temporary folder (a `main` branch, PR heads, PR merges, train merges) and runs the script in process
with the fake `gh` (fake-gh/), which answers `gh pr view` and `gh pr list` from JSON files, so no test calls a code host.
Each TestCase class covers one rule of merge-replay.py, named in its docstring; the recorded false positives are
the cases of fixtures/merge-replay-cases.json.

Usage: python3 -I -B run_merge_replay.py
"""
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.dont_write_bytecode = True
here = os.path.dirname(os.path.abspath(__file__))
kit = os.path.abspath(os.path.join(here, "..", ".."))
script = os.path.join(here, "..", "merge-replay.py")
wrapper = os.path.join(here, "..", "merge-replay")
fake_gh = os.path.join(here, "fake-gh")
fixture = os.path.join(here, "fixtures", "merge-replay-cases.json")
old_step_two_evidence = os.path.join(here, "fixtures", "merge-replay-old-step-two.json")
REASONS = ["`already in base`", "`contained in #<n>`", "`main into train`", "`not a PR merge`", "`duplicate`"]


def git(cwd, *args):
    result = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                             "-c", "init.defaultBranch=main", "-C", cwd] + list(args),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode != 0:
        raise AssertionError("git %r failed: %s" % (args, result.stderr))
    return result.stdout.strip()


def load_module(path):
    spec = importlib.util.spec_from_file_location("merge_replay_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_doc(*parts):
    with open(os.path.join(kit, *parts)) as f:
        return " ".join(f.read().split())


TRAIN_DOC = ("workflows", "merge-train.md")  # the merge train workflow, whose Build section holds the replay (#2456)


def outcomes(out):
    """{input: 'applied' or the skip reason} from a replay's output; an applied merge is keyed by its PR number."""
    found = {}
    for line in out.splitlines():
        applied = re.match(r"applied \d+\. \S+ #(\S+)$", line)
        skipped = re.match(r"skipped #?(\S+) (.+)$", line)
        if applied:
            found[applied.group(1)] = "applied"
        elif skipped:
            found[skipped.group(1)] = skipped.group(2)
    return found


class Result(object):
    def __init__(self, code, out, err):
        self.code, self.out, self.err = code, out, err
        self.lines = out.splitlines()
        self.applied = [line for line in self.lines if line.startswith("applied ")]


class Scratch(object):
    """What the replay's scratch repository holds after it applied the merges, read before the script removes it:
    `subjects` and `parents` of its first-parent history after the base (oldest first), the final `tree`, and the
    content of every `files`."""

    def __init__(self, path, tip, base):
        self.tree = git(path, "rev-parse", tip + "^{tree}")
        log = git(path, "log", "--first-parent", "--reverse", "--format=%s|%P", "%s..%s" % (base, tip))
        rows = [line.split("|", 1) for line in log.splitlines()]
        self.subjects = [subject for subject, parents in rows]
        self.parents = [parents.split() for subject, parents in rows]
        self.files = {name: git(path, "show", "%s:%s" % (tip, name))
                      for name in git(path, "ls-tree", "-r", "--name-only", tip).splitlines()}


class Repo(object):
    """A repository with `main` and the commits a train and its PRs make."""

    def __init__(self, test):
        self.path = tempfile.mkdtemp(prefix="merge-replay-test-")
        test.addCleanup(shutil.rmtree, self.path)
        git(self.path, "init", "-q", "-b", "main")
        self.write("a.txt", "a\n")
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "-m", "base")
        self.train_name = None

    def write(self, name, text):
        with open(os.path.join(self.path, name), "w") as f:
            f.write(text)

    def rev(self, ref):
        return git(self.path, "rev-parse", ref)

    def head(self, name, parent="main", file=None, text=None):
        """A commit on `parent` that adds <name>.txt (or writes `text` to `file`); main stays checked out."""
        git(self.path, "checkout", "-q", "--detach", parent)
        self.write(file or name + ".txt", text or name + "\n")
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "-m", "work " + name)
        sha = self.rev("HEAD")
        git(self.path, "checkout", "-q", "main")
        return sha

    def merge_pr(self, number, head, *options):
        git(self.path, "checkout", "-q", "main")
        git(self.path, "merge", "-q", "--no-ff", *options, "-m",
            "Merge pull request #%d from Org/issue-%d-work" % (number, number), head)
        return self.rev("HEAD")

    def train_start(self, name="train/2026-11-20-1330"):
        self.train_name = name
        git(self.path, "checkout", "-q", "-b", name, "main")

    def train_merge(self, head):
        """Merges a head the way the train does (`git merge --no-edit`): the first head fast-forwards, so it has no
        merge commit of its own; each later head gets a `Merge commit '<sha>' into train/...` merge."""
        git(self.path, "merge", "-q", "-m", "Merge commit '%s' into %s" % (head, self.train_name), head)
        return self.rev("HEAD")

    def advance_main(self, number, head):
        merged = self.merge_pr(number, head)
        git(self.path, "checkout", "-q", self.train_name)
        return merged

    def train_sync(self, remote=False):
        """Merges main into the train: `Merge branch 'main' into ...`, or with `remote` the subject git writes for
        `git merge origin/main`, `Merge remote-tracking branch 'origin/main' into ...`."""
        subject = ("Merge remote-tracking branch 'origin/main' into " if remote else "Merge branch 'main' into ")
        git(self.path, "merge", "-q", "--no-ff", "-m", subject + self.train_name, "main")
        return self.rev("HEAD")

    def train_land(self, number):
        git(self.path, "checkout", "-q", "main")
        git(self.path, "merge", "-q", "--no-ff", "-m", "Merge pull request #%d from Org/%s" % (number, self.train_name),
            self.train_name)
        return self.rev("HEAD")

    def merge_with_edit(self, number, head, *options, **edit):
        """A PR merge on main whose merge commit also holds `edit` (file name -> text), made after the merge itself."""
        git(self.path, "checkout", "-q", "main")
        git(self.path, "merge", "-q", "--no-ff", "--no-commit", *(list(options) + [head]))
        for name, text in edit.items():
            self.write(name, text)
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "-m", "Merge pull request #%d from Org/issue-%d-work" % (number, number))
        return self.rev("HEAD")

    def train(self, number, head_numbers, name="train/2026-11-20-1330"):
        """Heads for head_numbers, merged into a train that lands as PR `number`: (heads, hosts, landing). hosts[n] is
        the merge commit the code host reports for PR n, as the real one does for train #2346: the head's own child
        merge, or for the fast-forwarded first head the next child merge (landing when there is none)."""
        heads = {n: self.head("pr%d" % n) for n in head_numbers}
        self.train_start(name)
        merges = [self.train_merge(heads[n]) for n in head_numbers]
        landing = self.train_land(number)
        hosts = {}
        for index, n in enumerate(head_numbers):
            later = merges[index + 1] if index + 1 < len(merges) else landing
            hosts[n] = later if merges[index] == heads[n] else merges[index]
        return heads, hosts, landing


class ReplayCase(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(self)
        self.tmp = tempfile.mkdtemp(prefix="merge-replay-gh-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.views, self.prs = {}, []
        self.scratch = None  # the Scratch of the last replay that applied merges, else None
        self.gh_fails = None  # the text the fake gh fails with, when set

    def replay_module(self):
        return load_module(script)

    def pr(self, number, state, head, merge=None):
        """The code host's answer for PR <number>, and its head for the search by head."""
        self.views[str(number)] = {"number": number, "state": state, "headRefOid": head,
                                   "mergeCommit": {"oid": merge} if merge else None}
        self.prs.append({"number": number, "headRefOid": head, "state": state})

    def environment(self):
        files = {"FAKE_GH_VIEW": self.views, "FAKE_GH_PRS": self.prs}
        env = {"PATH": fake_gh + os.pathsep + os.environ["PATH"], "HOME": self.tmp, "LANG": "C",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "FAKE_GH_LOG": os.path.join(self.tmp, "gh.log"), "TMPDIR": self.tmp}
        if self.gh_fails:
            env["FAKE_GH_FAIL"] = self.gh_fails
        for name, value in files.items():
            env[name] = os.path.join(self.tmp, name + ".json")
            with open(env[name], "w") as f:
                json.dump(value, f)
        return env

    def replay(self, *args):
        """Runs the script in process. self.scratch holds what its scratch repository held after it applied the
        merges (read before the script removes it), or None when it applied none."""
        out, err = io.StringIO(), io.StringIO()
        module = self.replay_module()
        self.scratch = None
        apply_all = module.apply_all

        def spy(history, scratch, applied):
            tip = apply_all(history, scratch, applied)
            self.scratch = Scratch(scratch, tip, history.base)
            return tip

        previous = os.getcwd()
        os.chdir(self.repo.path)
        try:
            with unittest.mock.patch.dict(os.environ, self.environment()), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err), unittest.mock.patch.object(module, "apply_all", spy):
                try:
                    code = module.main(list(args))
                except Exception as error:  # a crash is a wrong answer for the assertions, not an error of the test
                    code = "crashed with %r" % (error,)
        finally:
            os.chdir(previous)
        return Result(code, out.getvalue(), err.getvalue())

    def documented(self, recorded_base, main_head, included):
        """Runs the invocation the Build section of merge-train.md gives, with its placeholders filled: the replay of
        what the train's record holds."""
        found = re.search(r"`(\"\$kit/scripts/merge-replay\" [^`]*)`", read_doc(*TRAIN_DOC))
        self.assertIsNotNone(found, "merge-train.md gives no `\"$kit/scripts/merge-replay\" ...` invocation")
        values = {"<recorded-base>": recorded_base, "<main-head>": main_head}
        argv = []
        for word in found.group(1).split()[1:]:
            if word == "<included>...":
                argv += included
            else:
                self.assertTrue(not word.startswith("<") or word in values,
                                "the documented invocation has a placeholder %r that names no value" % word)
                argv.append(values.get(word, word))
        return self.replay(*argv)

    def tree(self, ref):
        return self.repo.rev(ref + "^{tree}")


class TestRecordedFalsePositives(ReplayCase):
    """Rule 3, `already in base`: heads a train already put in main are never reported as applied (PR #2347). The
    replay is the one the Build section of merge-train.md documents."""

    def test_heads_already_in_base_are_not_applied(self):
        heads, hosts, landing = self.repo.train(2346, [2123, 2124, 2126])
        for number, head in heads.items():
            self.pr(number, "MERGED", head, hosts[number])
        main = self.repo.rev("main")
        result = self.documented(main, main, ["2123", "2124", "2126"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual([], result.applied, "reported applied although already in the base")
        for number in heads:
            self.assertIn("skipped #%d already in base" % number, result.lines)


class TestFixture(ReplayCase):
    """The recorded cases as a regression fixture. Each case lists every input's full expected outcome (`applied` or
    its skip reason); the documented replay's outcome for every input must equal it, so no already-in-base head is
    applied and every later merge is."""

    def cases(self):
        with open(fixture) as f:
            return json.load(f)["cases"]

    def new_train_included(self, case, heads):
        """The new train's Included PRs for the case's recorded heads, as merge-train.md's Build says: merge each onto
        a train cut from main's head; it is included only when git merged something (not `Already up to date.`). The
        case's `step_two` set to `pre-change` feeds the decision the pre-change step 2's data instead: every head it
        merged is listed as included, whatever git said."""
        git(self.repo.path, "checkout", "-q", "-b", "train/new", "main")
        included = []
        for number in case["heads"]:
            said = git(self.repo.path, "merge", "--no-edit", heads[number])
            if case.get("step_two") == "pre-change" or said.splitlines()[0] != "Already up to date.":
                included.append(number)
        git(self.repo.path, "checkout", "-q", "main")
        return included

    def run_case(self, case):
        self.repo = Repo(self)
        self.views, self.prs = {}, []
        heads, hosts, landing = self.repo.train(case["train"], case["heads"])
        base = self.repo.rev("main")
        for number, head in heads.items():
            self.pr(number, "MERGED", head, hosts[number])
        included = self.new_train_included(case, heads)
        self.assertEqual(case["new_train_included"], included, "already-landed heads reported as newly included")
        for number in case["landed"]:
            head = self.repo.head("pr%d" % number)
            self.pr(number, "MERGED", head, self.repo.merge_pr(number, head))
        result = self.documented(base, self.repo.rev("main"), [str(n) for n in case["heads"] + case["landed"]])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(case["expected"], outcomes(result.out), "outcome of an input differs from the fixture")

    def test_every_input_has_its_expected_outcome(self):
        for case in self.cases():
            with self.subTest(case=case["id"]):
                self.assertEqual(sorted(str(n) for n in case["heads"] + case["landed"]), sorted(case["expected"]),
                                 "the fixture gives no expected outcome for an input, or one for no input")
                self.run_case(case)


class TestFixtureGuardsTheCause(unittest.TestCase):
    """The fixture test fails when the `already in base` rule is taken out: it guards the cause (criterion 5)."""

    def run_fixture(self, module, cases=None):
        """Runs TestFixture itself, with the module under test, and with `cases` in place of the fixture's."""
        class WithModule(TestFixture):
            def replay_module(self):
                return module

            def cases(self):
                return cases if cases is not None else super().cases()

        suite = unittest.defaultTestLoader.loadTestsFromTestCase(WithModule)
        return unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)

    def fixture_cases(self):
        with open(fixture) as f:
            cases = json.load(f)["cases"]
        self.assertEqual("PR #2347", cases[0]["id"])
        self.assertEqual("already in base", cases[0]["expected"]["2123"], "the fixture's first case changed")
        return cases

    def test_fixture_test_fails_when_the_inclusion_is_fed_the_pre_change_step_two_data(self):
        """The facts stay (train #2346 holds #2123, #2124 and #2126; the base is after it; git says `Already up to
        date.` for each) and the expected outcome stays (nothing newly included, every head already in base). Only the
        step 2 data changes: the case's train lists the already-landed heads as merged onto the new train, as the
        pre-change step 2 recorded them. The same fixture test fails because #2123 is reported as newly included. The
        guard also needs the UNMUTATED fixture test to pass, so it fails on the pre-change replay (which applies every
        recorded head) and passes on the fixed one."""
        cases = self.fixture_cases()
        self.assertEqual([], cases[0]["new_train_included"])
        unmutated = self.run_fixture(load_module(script))
        self.assertTrue(unmutated.wasSuccessful(), "the unmutated fixture test fails: %r" % (
            [text for _, text in unmutated.failures + unmutated.errors],))
        cases[0]["step_two"] = "pre-change"
        result = self.run_fixture(load_module(script), cases)
        self.assertEqual(1, len(result.failures), "the changed case does not fail the fixture test exactly once")
        self.assertEqual([], result.errors)
        test, text = result.failures[0]
        self.assertIn("test_every_input_has_its_expected_outcome", test.id())
        self.assertIn("already-landed heads reported as newly included", text)
        self.assertIn("2123", text)

    def test_unpatched_fixture_test_passes(self):
        result = self.run_fixture(load_module(script))
        self.assertTrue(result.wasSuccessful(), "the fixture test fails on the unpatched script: %r" % (
            [text for _, text in result.failures + result.errors],))


class TestUnmergedPrs(ReplayCase):
    """Rule 4 (criteria 3 and 7): a PR number with no merge commit on main is refused whatever its state, naming it;
    nothing is applied, not even the merged PR given with it."""

    def refused(self, state, number):
        merged = self.repo.head("pr11")
        base = self.repo.rev("main")
        self.pr(11, "MERGED", merged, self.repo.merge_pr(11, merged))
        self.pr(number, state, self.repo.head("pr%d" % number))
        result = self.replay("--base", base, "11", str(number))
        self.assertEqual(2, result.code, result.out)
        self.assertIn("#%d" % number, result.err)
        self.assertIn("it is %s and has no merge commit on main" % state.lower(), result.err)
        self.assertEqual("", result.out)
        self.assertIsNone(self.scratch, "the replay applied merges before it refused the input")

    def test_open_pr_is_refused_naming_it(self):
        self.refused("OPEN", 41)

    def test_closed_pr_whose_head_is_not_on_main_is_refused_naming_it(self):
        self.refused("CLOSED", 42)

    def test_open_or_closed_pr_is_refused_even_when_the_host_returns_a_merge_commit_on_main(self):
        """Criterion 3: a PR that is not MERGED is never applied, whatever merge commit the host reports for it."""
        for state, number in (("OPEN", 43), ("CLOSED", 44)):
            with self.subTest(state=state):
                base = self.repo.rev("main")
                head = self.repo.head("pr%d" % number)
                self.pr(number, state, head, self.repo.merge_pr(number, head))
                result = self.replay("--base", base, str(number))
                self.assertEqual(2, result.code, result.out)
                self.assertIn("#%d" % number, result.err)
                self.assertIn("it is %s, not merged" % state.lower(), result.err)
                self.assertEqual("", result.out)
                self.assertIsNone(self.scratch, "the replay applied a PR that is not merged")


class TestClosedPrOnMain(ReplayCase):
    """Rule 4 (criterion 7): a CLOSED PR has no merge commit, so it is refused, naming it, even when its head is on
    main (in a train applied now, or in the base): nothing is applied and nothing is printed."""

    def refused(self, base, landing_input):
        result = self.replay("--base", base, *landing_input)
        self.assertEqual(2, result.code, result.out)
        self.assertIn("#2123", result.err)
        self.assertIn("it is closed and has no merge commit on main", result.err)
        self.assertEqual("", result.out)
        self.assertIsNone(self.scratch, "the replay applied merges before it refused the input")

    def test_closed_pr_whose_head_is_in_a_train_applied_now_is_refused(self):
        heads, children, landing = self.repo.train(2346, [2123])
        self.pr(2123, "CLOSED", heads[2123])
        self.pr(2346, "MERGED", self.repo.rev("main^2"), landing)
        self.refused(self.repo.rev("main^1"), ["2346", "2123"])

    def test_closed_pr_whose_head_is_in_the_base_is_refused(self):
        heads, children, landing = self.repo.train(2346, [2123])
        self.pr(2123, "CLOSED", heads[2123])
        self.refused(self.repo.rev("main"), ["2123"])


class TestApplyOrder(ReplayCase):
    """Rule 1: merges are applied once, in the order they landed on main, whatever the order of the inputs."""

    def landed(self):
        base = self.repo.rev("main")
        merges = {}
        for number in (11, 12):
            head = self.repo.head("pr%d" % number)
            merges[number] = self.repo.merge_pr(number, head)
            self.pr(number, "MERGED", head, merges[number])
        return base, merges

    def test_applied_in_merge_order_not_input_order(self):
        base, merges = self.landed()
        result = self.replay("--base", base, "12", "11")
        self.assertEqual(["applied 1. %s #11" % merges[11], "applied 2. %s #12" % merges[12]], result.applied)

    def test_repeated_input_applied_once(self):
        base, merges = self.landed()
        result = self.replay("--base", base, "11", merges[11])
        self.assertEqual(["applied 1. %s #11" % merges[11]], result.applied)
        self.assertIn("skipped %s duplicate" % merges[11], result.lines)

    def test_scratch_history_is_in_main_order_whatever_the_input_order(self):
        base, merges = self.landed()
        self.replay("--base", base, "12", "11")
        self.assertEqual(["merge-replay #11", "merge-replay #12"], self.scratch.subjects)

    def test_a_merge_named_twice_is_one_commit_in_the_scratch_history(self):
        base, merges = self.landed()
        self.replay("--base", base, "12", "11", merges[11], merges[12])
        self.assertEqual(["merge-replay #11", "merge-replay #12"], self.scratch.subjects)

    def test_scratch_tree_has_the_change_of_each_applied_merge(self):
        base, merges = self.landed()
        self.replay("--base", base, "12", "11")
        self.assertEqual({"a.txt": "a", "pr11.txt": "pr11", "pr12.txt": "pr12"}, self.scratch.files)
        self.assertEqual(self.tree(merges[12]), self.scratch.tree)

    def test_a_later_merge_that_edits_what_the_earlier_one_added_ends_with_the_later_content(self):
        base = self.repo.rev("main")
        first = self.repo.head("one", file="shared.txt", text="first\n")
        self.pr(21, "MERGED", first, self.repo.merge_pr(21, first))
        second = self.repo.head("two", parent="main", file="shared.txt", text="second\n")
        merged = self.repo.merge_pr(22, second)
        self.pr(22, "MERGED", second, merged)
        result = self.replay("--base", base, "22", "21")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("second", self.scratch.files["shared.txt"])
        self.assertEqual(self.tree(merged), self.scratch.tree)

    def test_merge_whose_change_does_not_apply_is_refused_naming_its_input(self):
        """#22 edits a file #21 added; #21 is not an input, so #22's change has nothing to edit."""
        base = self.repo.rev("main")
        first = self.repo.head("one", file="shared.txt", text="first\n")
        self.pr(21, "MERGED", first, self.repo.merge_pr(21, first))
        second = self.repo.head("two", parent="main", file="shared.txt", text="second\n")
        self.pr(22, "MERGED", second, self.repo.merge_pr(22, second))
        result = self.replay("--base", base, "22")
        self.assertEqual(2, result.code, result.out)
        self.assertIn("#22", result.err)
        self.assertEqual("", result.out)


class TestMergeDelta(ReplayCase):
    """Rule 1: a merge is applied as its change from its first parent, so an edit or a conflict resolution that only
    the merge commit holds is applied too, and the scratch tree equals main's tree at that merge."""

    def test_edit_made_only_in_the_merge_commit_is_applied(self):
        base = self.repo.rev("main")
        head = self.repo.head("feature")
        merged = self.repo.merge_with_edit(5, head, **{"only-in-merge.txt": "added by the merge\n"})
        self.pr(5, "MERGED", head, merged)
        result = self.replay("--base", base, "5")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("added by the merge", self.scratch.files.get("only-in-merge.txt"))
        self.assertEqual(self.tree(merged), self.scratch.tree)

    def test_conflict_resolution_recorded_only_in_the_merge_commit_is_applied(self):
        feature = self.repo.head("feature", file="a.txt", text="feature\n")
        self.repo.write("a.txt", "main\n")
        git(self.repo.path, "commit", "-q", "-am", "main edits a.txt")
        base = self.repo.rev("main")
        merged = self.repo.merge_with_edit(6, feature, "-s", "ours", **{"a.txt": "resolved\n"})
        self.pr(6, "MERGED", feature, merged)
        result = self.replay("--base", base, "6")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual("resolved", self.scratch.files["a.txt"])
        self.assertEqual(self.tree(merged), self.scratch.tree)


class TestNestedPrMerge(ReplayCase):
    """Rule 3: a PR merge that is on main only inside a train, through the train merge's second parent, is not on
    main's first-parent line. It is contained in the merge that landed it, and that merge is applied once, in its
    place, whether the inputs hold the nested merge alone, the train merge too, or the train merge first."""

    def nested(self):
        inner, other = self.repo.head("inner"), self.repo.head("other")
        self.base = self.repo.rev("main")
        self.repo.train_start()
        git(self.repo.path, "merge", "-q", "--no-ff", "-m", "Merge pull request #7 from Org/inner", inner)
        self.inside = self.repo.rev("HEAD")
        child = self.repo.train_merge(other)
        self.landing = self.repo.train_land(8)
        self.pr(7, "MERGED", inner, self.inside)
        self.pr(8, "MERGED", child, self.landing)
        self.pr(9, "MERGED", other, child)
        self.expected = ["applied 1. %s #8" % self.landing, "  contains %s #7" % self.inside,
                         "  contains %s #9" % other]

    def check(self, names, skipped):
        result = self.replay("--base", self.base, *names)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(self.expected, [line for line in result.lines if line.startswith(("applied", "  contains"))])
        self.assertEqual(skipped, [line for line in result.lines if line.startswith("skipped")])
        self.assertEqual(["merge-replay #8"], self.scratch.subjects)
        self.assertEqual(self.tree(self.landing), self.scratch.tree)

    def test_nested_pr_merge_alone_is_applied_through_the_train_merge(self):
        self.nested()
        self.check(["7"], ["skipped #7 contained in #8"])

    def test_nested_pr_merge_with_the_train_merge_is_applied_once_whatever_the_order(self):
        self.nested()
        self.check(["7", "8"], ["skipped #7 contained in #8"])
        self.check(["8", "7"], ["skipped #7 contained in #8"])

    def test_nested_pr_merge_given_by_its_sha_is_contained_in_the_train_merge(self):
        self.nested()
        self.check([self.inside], ["skipped %s contained in #8" % self.inside])


class TestMainIntoTrain(ReplayCase):
    """Rule 3: `main into train` and `not a PR merge` skip a merge commit that is not a PR merge."""

    def synced(self):
        first, second, third = self.repo.head("pr1"), self.repo.head("pr2"), self.repo.head("pr3")
        base = self.repo.rev("main")
        self.repo.train_start()
        self.repo.train_merge(first)
        child = self.repo.train_merge(second)
        self.repo.advance_main(3, third)
        sync = self.repo.train_sync()
        landing = self.repo.train_land(9)
        self.pr(1, "MERGED", first, child)
        self.pr(2, "MERGED", second, child)
        self.pr(9, "MERGED", self.repo.rev("main^2"), landing)
        return base, child, sync, landing

    def test_merge_of_main_is_skipped_main_into_train(self):
        base, child, sync, landing = self.synced()
        result = self.replay("--base", base, sync)
        self.assertIn("skipped %s main into train" % sync, result.lines)
        self.assertEqual([], result.applied)

    def test_train_child_merge_commit_reached_by_sha_is_skipped_not_a_pr_merge(self):
        base, child, sync, landing = self.synced()
        result = self.replay("--base", base, child)
        self.assertIn("skipped %s not a PR merge" % child, result.lines)
        self.assertEqual([], result.applied)

    def test_main_into_train_commit_inside_a_train_adds_nothing_to_contains(self):
        base, child, sync, landing = self.synced()
        result = self.replay("--base", base, "9")
        self.assertEqual(["  contains %s #1" % self.repo.rev(child + "^1"),
                          "  contains %s #2" % self.repo.rev(child + "^2")],
                         [line for line in result.lines if line.startswith("  contains")])

    def test_remote_tracking_sync_after_the_fast_forwarded_first_pr_is_not_taken_for_its_head(self):
        """`git merge origin/main` on the train writes `Merge remote-tracking branch 'origin/main' into train/...`."""
        first, second, third = self.repo.head("pr1"), self.repo.head("pr2"), self.repo.head("pr3")
        base = self.repo.rev("main")
        self.repo.train_start()
        self.repo.train_merge(first)
        self.repo.advance_main(3, third)
        self.repo.train_sync(remote=True)
        child = self.repo.train_merge(second)
        landing = self.repo.train_land(9)
        self.pr(1, "MERGED", first, child)
        self.pr(2, "MERGED", second, child)
        self.pr(9, "MERGED", self.repo.rev("main^2"), landing)
        result = self.replay("--base", base, "9")
        self.assertEqual(["  contains %s #1" % first, "  contains %s #2" % second],
                         [line for line in result.lines if line.startswith("  contains")])


class TestRefusals(ReplayCase):
    """Rule 4: an input that cannot be resolved to a commit on main is refused, naming it, with nothing on stdout."""

    def assertRefused(self, result, name):
        self.assertEqual(2, result.code)
        self.assertIn(name, result.err)
        self.assertEqual("", result.out)

    def test_unknown_sha_refused(self):
        name = "deadbeef" * 5
        self.assertRefused(self.replay("--base", self.repo.rev("main"), name), name)

    def test_sha_not_on_main_refused(self):
        side = self.repo.head("side")
        self.assertRefused(self.replay("--base", self.repo.rev("main"), side), side)

    def test_unknown_pr_number_refused(self):
        self.assertRefused(self.replay("--base", self.repo.rev("main"), "999"), "#999")

    def test_merged_pr_without_merge_commit_refused(self):
        self.pr(77, "MERGED", self.repo.head("pr77"))
        self.assertRefused(self.replay("--base", self.repo.rev("main"), "77"), "#77")

    def test_pr_merge_commit_not_on_main_refused(self):
        side = self.repo.head("side")
        self.pr(78, "MERGED", side, side)
        self.assertRefused(self.replay("--base", self.repo.rev("main"), "78"), "#78")

    def test_unknown_base_refused(self):
        self.assertRefused(self.replay("--base", "nonesuch"), "nonesuch")

    def test_pr_in_an_unknown_state_refused(self):
        base = self.repo.rev("main")
        head = self.repo.head("pr79")
        self.pr(79, "WEIRD", head, self.repo.merge_pr(79, head))
        result = self.replay("--base", base, "79")
        self.assertRefused(result, "#79")
        self.assertIn("WEIRD", result.err)

    def test_wrapper_refuses_an_unknown_sha_with_exit_2(self):
        self.assertTrue(os.path.isfile(wrapper), "the merge-replay wrapper is missing")
        env = self.environment()
        result = subprocess.run([wrapper, "--base", self.repo.rev("main"), "deadbeef" * 5], cwd=self.repo.path,
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(2, result.returncode)
        self.assertIn("deadbeef" * 5, result.stderr)


class TestReport(ReplayCase):
    """Rule 5: the output lists every applied merge, SHA and PR number, in order, and every skipped input with why."""

    def mixed(self):
        heads = {n: self.repo.head("pr%d" % n) for n in (101, 102, 105, 106)}
        m105 = self.repo.merge_pr(105, heads[105])
        self.base = self.repo.rev("main")
        self.repo.train_start()
        self.repo.train_merge(heads[106])
        self.m101 = self.repo.advance_main(101, heads[101])
        self.m102 = self.repo.advance_main(102, heads[102])
        self.sync = self.repo.train_sync()
        self.repo.train_land(106)
        self.pr(101, "MERGED", heads[101], self.m101)
        self.pr(102, "MERGED", heads[102], self.m102)
        self.pr(105, "MERGED", heads[105], m105)
        result = self.replay("--base", self.base, "102", "101", "105", self.m101, self.sync)
        self.assertEqual(0, result.code, result.err)
        return result

    def test_lists_every_applied_merge_with_sha_and_pr_in_order(self):
        result = self.mixed()
        self.assertEqual("merge-replay: base %s, main %s" % (self.base, self.repo.rev("main")), result.lines[0])
        self.assertEqual(["applied 1. %s #101" % self.m101, "applied 2. %s #102" % self.m102], result.applied)

    def test_lists_every_skipped_pr_with_its_reason(self):
        result = self.mixed()
        self.assertEqual(["skipped #105 already in base", "skipped %s duplicate" % self.m101,
                          "skipped %s main into train" % self.sync],
                         [line for line in result.lines if line.startswith("skipped")])
        self.assertEqual(["summary: 2 applied, 3 skipped", "tree " + self.tree(self.m102)], result.lines[-2:])

    def test_a_failing_lookup_of_the_prs_of_a_train_prints_nothing_on_stdout(self):
        self.repo.train(2346, [1, 2])
        self.gh_fails = "API rate limit exceeded"
        result = self.replay("--base", self.repo.rev("main^1"))
        self.assertEqual(2, result.code, result.out)
        self.assertEqual("", result.out)
        self.assertIn("rate limit", result.err)

    def test_train_merge_lists_the_prs_it_contains(self):
        heads, hosts, landing = self.repo.train(2346, [2123, 2124])
        for number, head in heads.items():
            self.pr(number, "MERGED", head, hosts[number])
        self.pr(2346, "MERGED", self.repo.rev("main^2"), landing)
        result = self.replay("--base", self.repo.rev("main^1"), "2346")
        self.assertEqual(["merge-replay: base %s, main %s" % (self.repo.rev("main^1"), landing),
                          "applied 1. %s #2346" % landing,
                          "  contains %s #2123" % heads[2123], "  contains %s #2124" % heads[2124],
                          "landed: #2346 #2123 #2124",
                          "summary: 1 applied, 0 skipped", "tree " + self.tree(landing)], result.lines)


class TestRealTrainShape(ReplayCase):
    """Rules 2 and 3 on the shape train #2346 really has: its first PR fast-forwards (no merge commit of its own), and
    the code host reports a PR's merge commit as a child merge of the train, never the landing merge."""

    def real(self):
        heads = {n: self.repo.head("pr%d" % n) for n in (2124, 2126, 2123)}
        base = self.repo.rev("main")
        self.repo.train_start()
        self.repo.train_merge(heads[2124])
        second = self.repo.train_merge(heads[2126])
        third = self.repo.train_merge(heads[2123])
        landing = self.repo.train_land(2346)
        self.pr(2124, "MERGED", heads[2124], second)
        self.pr(2126, "MERGED", heads[2126], second)
        self.pr(2123, "MERGED", heads[2123], third)
        self.pr(2346, "MERGED", third, landing)
        return self.replay("--base", base, "2126", "2123", "2124", "2346"), heads, landing

    def test_every_pr_of_a_train_is_listed_under_it_including_the_fast_forwarded_first(self):
        result, heads, landing = self.real()
        self.assertEqual(["  contains %s #%d" % (heads[n], n) for n in (2124, 2126, 2123)],
                         [line for line in result.lines if line.startswith("  contains")])
        self.assertEqual(["applied 1. %s #2346" % landing], result.applied)

    def test_each_pr_of_the_train_is_reported_contained_in_it(self):
        result, heads, landing = self.real()
        self.assertEqual(["skipped #2126 contained in #2346", "skipped #2123 contained in #2346",
                          "skipped #2124 contained in #2346"],
                         [line for line in result.lines if line.startswith("skipped")])

    def test_every_pr_of_a_stack_that_fast_forwarded_in_turn_is_listed(self):
        """base -> A -> B: merging PR A and then PR B into the train fast-forwards both times; the train has no child
        merge at all. PR A has two commits, so only its head is a PR's head."""
        first = self.repo.head("pa0")
        a = self.repo.head("pa", parent=first)
        b = self.repo.head("pb", parent=a)
        base = self.repo.rev("main")
        self.repo.train_start()
        self.repo.train_merge(a)
        self.repo.train_merge(b)
        landing = self.repo.train_land(9)
        self.pr(1, "MERGED", a, landing)
        self.pr(2, "MERGED", b, landing)
        result = self.replay("--base", base)
        self.assertEqual(["  contains %s #1" % a, "  contains %s #2" % b],
                         [line for line in result.lines if line.startswith("  contains")])

    def test_source_prs_that_share_the_landing_merge_each_get_their_own_outcome(self):
        """An all-fast-forward train: the host reports the landing merge as the merge commit of PRs #1 and #2 and of the
        train PR #9. Each source PR is contained in #9; #9 is applied once."""
        a = self.repo.head("pa")
        b = self.repo.head("pb", parent=a)
        base = self.repo.rev("main")
        self.repo.train_start()
        self.repo.train_merge(a)
        self.repo.train_merge(b)
        landing = self.repo.train_land(9)
        self.pr(1, "MERGED", a, landing)
        self.pr(2, "MERGED", b, landing)
        self.pr(9, "MERGED", b, landing)
        result = self.replay("--base", base, "1", "2", "9")
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["applied 1. %s #9" % landing], result.applied)
        self.assertEqual(["skipped #1 contained in #9", "skipped #2 contained in #9"],
                         [line for line in result.lines if line.startswith("skipped")])

    def test_the_train_pr_sharing_a_head_with_its_last_source_pr_is_not_the_source_pr(self):
        """A one-PR train #2346 holding #2123: both are merged and have the same head, and the host lists the train
        first. `contains` and `landed:` name #2123, not #2346."""
        heads, hosts, landing = self.repo.train(2346, [2123])
        self.pr(2346, "MERGED", heads[2123], landing)
        self.pr(2123, "MERGED", heads[2123], landing)
        result = self.replay("--base", self.repo.rev("main^1"))
        self.assertEqual(["  contains %s #2123" % heads[2123]],
                         [line for line in result.lines if line.startswith("  contains")])
        self.assertIn("landed: #2346 #2123", result.lines)

    def test_a_child_whose_head_landed_on_main_separately_before_the_train_is_not_listed(self):
        """PR #2's head went into the train, then merged on its own into main before the train landed: it brings no
        work through this train, so it is neither under `contains` nor on the `landed:` line."""
        first, second = self.repo.head("pr1"), self.repo.head("pr2")
        base = self.repo.rev("main")
        self.repo.train_start()
        self.repo.train_merge(first)
        child = self.repo.train_merge(second)
        self.repo.advance_main(5, second)
        self.repo.train_land(9)
        self.pr(1, "MERGED", first, child)
        self.pr(2, "MERGED", second, child)
        result = self.replay("--base", base)
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["  contains %s #1" % first], [line for line in result.lines if line.startswith("  contains")])
        self.assertIn("landed: #5 #9 #1", result.lines)

    def test_the_pr_of_a_head_is_a_merged_pr_never_an_open_one_sharing_the_head(self):
        heads, hosts, landing = self.repo.train(2346, [1, 2])
        self.pr(77, "OPEN", heads[2])
        self.pr(1, "MERGED", heads[1], hosts[1])
        self.pr(2, "MERGED", heads[2], hosts[2])
        result = self.replay("--base", self.repo.rev("main^1"))
        self.assertEqual(["  contains %s #1" % heads[1], "  contains %s #2" % heads[2]],
                         [line for line in result.lines if line.startswith("  contains")])
        self.assertIn("landed: #2346 #1 #2", result.lines)

    def test_head_without_a_pr_is_listed_with_a_question_mark(self):
        heads, hosts, landing = self.repo.train(2346, [1, 2])
        self.pr(1, "MERGED", heads[1], hosts[1])
        self.pr(2346, "MERGED", self.repo.rev("main^2"), landing)
        result = self.replay("--base", self.repo.rev("main^1"), "2346")
        self.assertEqual(["  contains %s #1" % heads[1], "  contains %s #?" % heads[2]],
                         [line for line in result.lines if line.startswith("  contains")])


class TestArguments(ReplayCase):
    """The command line: PR numbers are `<n>` or `#<n>` in ASCII digits, --main names the branch, a bad command line
    prints the usage and exits 2."""

    USAGE = "merge-replay: usage: merge-replay --base <ref> [--main <ref>] [<PR number or SHA>...]\n"

    def landed(self, number=11):
        base = self.repo.rev("main")
        head = self.repo.head("pr%d" % number)
        merged = self.repo.merge_pr(number, head)
        self.pr(number, "MERGED", head, merged)
        return base, merged

    def test_hash_form_is_a_pr_number(self):
        base, merged = self.landed()
        self.assertEqual(["applied 1. %s #11" % merged], self.replay("--base", base, "#11").applied)

    def test_full_width_digits_are_not_a_pr_number(self):
        base, merged = self.landed()
        name = "１１"
        result = self.replay("--base", base, name)
        self.assertEqual(2, result.code)
        self.assertIn(name, result.err)
        self.assertEqual("", result.out)

    def test_missing_base_prints_the_usage(self):
        result = self.replay()
        self.assertEqual((2, self.USAGE, ""), (result.code, result.err, result.out))

    def test_unknown_option_prints_the_usage(self):
        result = self.replay("--base", self.repo.rev("main"), "--bogus")
        self.assertEqual((2, self.USAGE, ""), (result.code, result.err, result.out))

    def test_main_option_without_a_value_prints_the_usage(self):
        result = self.replay("--base", self.repo.rev("main"), "--main")
        self.assertEqual((2, self.USAGE, ""), (result.code, result.err, result.out))

    def test_main_option_with_an_empty_value_prints_the_usage(self):
        result = self.replay("--base", self.repo.rev("main"), "--main", "")
        self.assertEqual((2, self.USAGE, ""), (result.code, result.err, result.out))

    def test_main_option_names_the_branch_whose_merges_are_replayed(self):
        base = self.repo.rev("main")
        head = self.repo.head("rel")
        git(self.repo.path, "checkout", "-q", "-b", "release", "main")
        git(self.repo.path, "merge", "-q", "--no-ff", "-m", "Merge pull request #5 from Org/x", head)
        merged = self.repo.rev("HEAD")
        git(self.repo.path, "checkout", "-q", "main")
        self.pr(5, "MERGED", head, merged)
        result = self.replay("--base", base, "--main", "release", "5")
        self.assertEqual(["applied 1. %s #5" % merged], result.applied)
        self.assertEqual("merge-replay: base %s, main %s" % (base, merged), result.lines[0])


class TestDocumentedInvocation(ReplayCase):
    """The Build section of merge-train.md: the invocation it documents, run on a repository with an earlier train and new
    merges since the train's recorded base, applies the eligible merges and excludes what the earlier train put in
    main."""

    def test_applies_the_merges_since_the_recorded_base_and_skips_the_earlier_train(self):
        earlier, hosts, landing = self.repo.train(2200, [2001, 2002])
        for number, head in earlier.items():
            self.pr(number, "MERGED", head, hosts[number])
        recorded_base = self.repo.rev("main")
        merges = {}
        for number in (11, 12):
            head = self.repo.head("pr%d" % number)
            merges[number] = self.repo.merge_pr(number, head)
            self.pr(number, "MERGED", head, merges[number])
        heads, hosts, landing = self.repo.train(2300, [2301, 2302], name="train/2026-11-21-0900")
        for number, head in heads.items():
            self.pr(number, "MERGED", head, hosts[number])
        self.pr(2300, "MERGED", self.repo.rev("main^2"), landing)
        result = self.documented(recorded_base, self.repo.rev("main"),
                                 ["2001", "2002", "11", "12", "2301", "2302", "2300"])
        self.assertEqual(0, result.code, result.err)
        self.assertEqual(["applied 1. %s #11" % merges[11], "applied 2. %s #12" % merges[12],
                          "applied 3. %s #2300" % landing], result.applied)
        self.assertEqual({"2001": "already in base", "2002": "already in base", "11": "applied", "12": "applied",
                          "2301": "contained in #2300", "2302": "contained in #2300", "2300": "applied"},
                         outcomes(result.out))
        self.assertIn("landed: #11 #12 #2300 #2301 #2302", result.lines)
        self.assertEqual(["merge-replay #11", "merge-replay #12", "merge-replay #2300"], self.scratch.subjects)
        self.assertEqual(self.tree("main"), self.scratch.tree)
        self.assertEqual(["pr11.txt", "pr12.txt", "pr2001.txt", "pr2002.txt", "pr2301.txt", "pr2302.txt"],
                         sorted(name for name in self.scratch.files if name != "a.txt"))


class TestLandedSinceTheRecord(ReplayCase):
    """The report's `landed:` line, from `landed_prs`, is what the replay records as landed on main since the train's
    base: the PR of each applied merge and each PR under it, never a skipped input. It is recorded apart from the new
    train's Included PRs, which are the Ready PRs whose head merge changed the train. On the recorded cases, run as step 2
    documents, no already-landed head is on it."""

    def landed(self, result):
        lines = [line for line in result.lines if line.startswith("landed:")]
        self.assertEqual(1, len(lines), "the report has no `landed:` line: %r" % result.out)
        return [] if lines[0] == "landed: none" else [word.lstrip("#") for word in lines[0].split()[1:]]

    def test_recorded_cases_record_as_landed_only_what_landed_since_the_base(self):
        with open(fixture) as f:
            cases = json.load(f)["cases"]
        for case in cases:
            with self.subTest(case=case["id"]):
                self.repo = Repo(self)
                self.views, self.prs = {}, []
                heads, hosts, landing = self.repo.train(case["train"], case["heads"])
                base = self.repo.rev("main")
                for number, head in heads.items():
                    self.pr(number, "MERGED", head, hosts[number])
                for number in case["landed"]:
                    head = self.repo.head("pr%d" % number)
                    self.pr(number, "MERGED", head, self.repo.merge_pr(number, head))
                recorded = [str(n) for n in case["heads"] + case["landed"]]
                result = self.documented(base, self.repo.rev("main"), recorded)
                self.assertEqual(0, result.code, result.err)
                landed = self.landed(result)
                self.assertEqual([], [n for n in landed if int(n) in case["heads"]],
                                 "already-landed heads reported as landed since the base")
                self.assertEqual([str(n) for n in case["landed_since_base"]], landed)


class TestPreChangeWorkflow(ReplayCase):
    """The recorded cause (criteria 1 and 9): the workflow before #2305, step 2 of full-matrix.md at 33eec02ea, run
    literally on the recorded cases. It cuts a train from main's head, merges each recorded PR head onto it in turn and
    lists each PR as included, so a head an earlier train already put in main is included although git prints `Already
    up to date.`. fixtures/merge-replay-old-step-two.json is the recorded run; this test reruns it and compares."""

    def run_old_step_two(self, case):
        self.repo = Repo(self)
        heads, hosts, landing = self.repo.train(case["train"], case["heads"])
        git(self.repo.path, "checkout", "-q", "-b", "train/step-two-run", "main")
        merges = []
        for number in case["heads"]:
            result = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-C",
                                     self.repo.path, "merge", "--no-edit", heads[number]], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, universal_newlines=True)
            merges.append({"pr": number, "exit": result.returncode, "output": result.stdout.strip().splitlines()[0]})
        return {"id": case["id"], "train_before": "main already holds train #%d" % case["train"], "merges": merges,
                "included": [merge["pr"] for merge in merges]}

    def test_the_recorded_run_is_what_the_old_step_two_does_on_the_recorded_cases(self):
        with open(fixture) as f:
            cases = json.load(f)["cases"]
        with open(old_step_two_evidence) as f:
            recorded = json.load(f)
        self.assertEqual([case["id"] for case in cases], [case["id"] for case in recorded["cases"]])
        for case, evidence in zip(cases, recorded["cases"]):
            with self.subTest(case=case["id"]):
                run = self.run_old_step_two(case)
                self.assertEqual(evidence, run, "the recorded run differs from a fresh run")
                self.assertEqual({(0, "Already up to date.")}, {(m["exit"], m["output"]) for m in run["merges"]})
                self.assertEqual(case["heads"], run["included"], "every already-landed head is included")
                changed = [m["pr"] for m in run["merges"] if m["output"] != "Already up to date."]
                self.assertEqual([], changed, "the new rule, Ready heads whose merge changed the train, includes none")


class TestDocumentWiring(unittest.TestCase):
    """The train's document runs merge-replay and lists only what it applies; the replays and rules are written down."""

    def test_the_train_workflow_runs_merge_replay_before_merging(self):
        text = read_doc(*TRAIN_DOC)
        self.assertIn('"$kit/scripts/merge-replay" --base <recorded-base> --main <main-head> <included>...', text)
        self.assertIn("head is the recorded `Ready at <sha>` head", text)
        self.assertIn("The record lists each pull request whose head merge changed the train.", text)
        self.assertIn("listed as skipped `already in base`, never as included", text)
        self.assertIn("the `landed:` line, which is recorded apart and is never the Included PRs", text)

    def test_the_train_workflow_lists_a_merge_that_changes_nothing_as_already_in_base(self):
        text = read_doc(*TRAIN_DOC)
        self.assertIn("`Already up to date.`", text)
        self.assertIn("is listed as skipped `already in base`, never as included", text)

    def test_no_document_or_docstring_keeps_the_open_and_closed_unmerged_skips(self):
        docstring = " ".join((load_module(script).__doc__ or "").split())
        for name, text in (("docstring", docstring), ("merge-train.md", read_doc(*TRAIN_DOC)),
                           ("branching-and-queue.md", read_doc("workflows", "branching-and-queue.md"))):
            self.assertNotIn("`closed unmerged`", text, name)
            self.assertNotIn("`open`", text, name)

    def test_docstring_states_the_first_parent_and_merge_delta_rules(self):
        docstring = " ".join((load_module(script).__doc__ or "").split())
        self.assertIn("on main's first-parent line", docstring)
        self.assertIn("its change from its first parent", docstring)
        self.assertIn("`landed: #<n> ...`", docstring)
        self.assertNotIn("a CLOSED PR's head", docstring)

    def test_the_train_workflow_lists_every_skip_reason(self):
        text = read_doc(*TRAIN_DOC)
        self.assertEqual([], [reason for reason in REASONS if reason not in text])

    def test_queue_and_train_documents_name_both_replays(self):
        for parts in (("project", "complete-checks.md"), ("workflows", "branching-and-queue.md")):
            text = read_doc(*parts)
            self.assertIn("queue-sim", text, parts)
            self.assertIn("merge-replay", text, parts)

    def test_docstring_and_workflow_state_every_reason(self):
        docstring = " ".join((load_module(script).__doc__ or "").split())
        workflow = read_doc("workflows", "branching-and-queue.md")
        self.assertEqual([], [reason for reason in REASONS if reason not in docstring], "docstring")
        self.assertEqual([], [reason for reason in REASONS if reason not in workflow], "workflow")


if __name__ == "__main__":
    unittest.main()
