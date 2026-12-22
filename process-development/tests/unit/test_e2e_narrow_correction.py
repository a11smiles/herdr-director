"""End to end: a correction that changes only the lines its review comments name keeps the reviews of the head it corrects
(runtime/narrow_correction.py). The review threads are read through the GitHub stub (review_threads.read_threads: startLine,
line, originalLine, isOutdated), the commits are a real git repository (force-push, base merge, rename, stacking), and the
journal record is taken through decide -> accept -> valid/stands, a forged record being refused at every step."""
import copy
import io
import subprocess
import unittest
from contextlib import redirect_stderr

from kit.runtime import narrow_correction as narrow
from kit.runtime import review_threads
from tests.e2e_project import E2E, git

LINES = ["line %02d" % n for n in range(1, 61)]


class Narrow(E2E):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "narrow-repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        self.write("a.py", LINES)
        self.write("b.py", LINES)
        self.write("tests_x/test_a.py", LINES)
        self.base = self.commit("base")
        self.gh.branch("work", self.base)
        self.pr = self.gh.pull("work", title="t")

    def write(self, name, lines):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n")

    def commit(self, message):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", message)
        return git(self.repo, "rev-parse", "HEAD")

    def edit(self, name, number, text, message="fix"):
        lines = (self.repo / name).read_text().splitlines()
        lines[number - 1] = text
        self.write(name, lines)
        return self.commit(message)

    def packet(self, head=None, **kwargs):
        """The thread packet of the round as the process measures it, from what the stub's host answers."""
        found = review_threads.read_threads(dict(slug="o/r"), self.pr)
        rows = [dict(row, number=index) for index, row in enumerate(found["threads"], 1)]
        return dict(gate="threads", issue=5, pr=self.pr, head=head or self.base, checks=[], threads=rows, numbered=True, mapped=True,
                    **kwargs)

    def measure(self, head, **kwargs):
        return narrow.measure(self.repo, self.base, head, [self.packet(**kwargs)])

    def refused(self, head, reason, packets=None):
        with self.assertRaises(narrow.NotNarrow) as caught:
            narrow.measure(self.repo, self.base, head, packets if packets is not None else [self.packet()])
        self.assertIn(reason, str(caught.exception))


class Measure(Narrow):
    def test_a_fix_inside_the_comment_range_is_narrow_and_names_its_thread_and_a_multiline_range_widens_it(self):
        thread = self.gh.thread(self.pr, path="a.py", line=20)
        head = self.edit("a.py", 22, "fixed")                                  # within MARGIN 3 of line 20
        facts = self.measure(head)
        self.assertEqual((facts["files"], facts["threads"], facts["lines"]), (["a.py"], [thread], 2))
        self.refused(self.edit("a.py", 30, "far"), "outside every comment's lines")
        git(self.repo, "reset", "-q", "--hard", self.base)
        self.gh.thread(self.pr, path="b.py", line=40, start=30)                # a comment over lines 30-40 covers 27-43
        self.assertEqual(narrow.measure(self.repo, self.base, self.edit("b.py", 28, "inside"), [self.packet()])["files"], ["b.py"])

    def test_the_thread_line_is_the_current_line_and_an_outdated_thread_covers_nothing(self):
        self.gh.thread(self.pr, path="a.py", line=20, outdated=True, original=20)
        head = self.edit("a.py", 20, "fixed")
        with self.assertRaises(narrow.NotNarrow) as caught:
            self.measure(head)
        self.assertIn("no review comment of the round has a current line range", str(caught.exception))
        found = review_threads.read_threads(dict(slug="o/r"), self.pr)["threads"][0]
        self.assertEqual((found["line"], found.get("outdated")), (20, True))      # the host's originalLine stands in for the lost line

    def test_a_file_without_a_comment_a_rename_a_delete_a_mode_change_a_lock_and_a_pipeline_file_are_refused(self):
        self.gh.thread(self.pr, path="a.py", line=20)
        self.write("a.py", LINES[:19] + ["x"] + LINES[20:])
        self.write("b.py", LINES[:5] + ["y"] + LINES[6:])
        self.refused(self.commit("two files"), "a file no comment of the round is on: b.py")
        git(self.repo, "reset", "-q", "--hard", self.base)
        git(self.repo, "mv", "a.py", "c.py")
        self.refused(self.commit("rename"), "a file renamed or retyped")
        git(self.repo, "reset", "-q", "--hard", self.base)
        git(self.repo, "rm", "-q", "a.py")
        self.refused(self.commit("delete"), "a file deleted")
        git(self.repo, "reset", "-q", "--hard", self.base)
        (self.repo / "a.py").chmod(0o755)
        self.refused(self.commit("mode"), "a file mode or type changed")
        git(self.repo, "reset", "-q", "--hard", self.base)
        self.write("yarn.lock", ["a"])
        self.refused(self.commit("lock"), "a file added: yarn.lock")

    def test_a_test_change_that_removes_lines_more_than_ten_commits_a_merge_and_forty_changed_lines_take_the_full_review(self):
        self.gh.thread(self.pr, path="tests_x/test_a.py", line=20)
        lines = LINES[:]
        del lines[19]
        self.write("tests_x/test_a.py", lines)
        self.refused(self.commit("removes"), "a test change that removes lines")
        git(self.repo, "reset", "-q", "--hard", self.base)
        for n in range(11):
            head = self.edit("tests_x/test_a.py", 20, "v%d" % n, "c%d" % n)
        self.refused(head, "11 commits")
        git(self.repo, "reset", "-q", "--hard", self.base)
        self.write("tests_x/test_a.py", LINES[:15] + ["w%d" % n for n in range(41)] + LINES[15:])
        self.refused(self.commit("wide"), "outside every comment's lines")

    def test_a_force_pushed_branch_is_measured_from_the_head_the_developer_was_given_not_from_the_lost_one(self):
        self.gh.thread(self.pr, path="a.py", line=20)
        lost = self.edit("a.py", 20, "first try")
        git(self.repo, "reset", "-q", "--hard", self.base)
        head = self.edit("a.py", 21, "second try")
        self.gh.mutate(lambda m: m["branches"]["work"].update(sha=head))
        self.assertEqual(self.measure(head)["lines"], 2)
        self.assertEqual(narrow.measure(self.repo, lost, head, [self.packet()])["lines"], 4)    # from the lost head the same fix would count double


class Records(Narrow):
    """decide -> accept -> valid/stands over a journal whose conformance and QA approved the base."""

    def setUp(self):
        super().setUp()
        self.thread = self.gh.thread(self.pr, path="a.py", line=20)
        self.task = dict(approvedPlan="plan", textDigest="text", stage="development", active=None)
        self.state = dict(tasks={"5": self.task}, actions={}, stages={})
        for stage in narrow.REVIEWED:
            key = "r-" + stage
            self.state["actions"][key] = dict(disposition="approved", inputHead=self.base, plan="plan", texts="text", stage=stage)
            self.state["stages"]["5/" + stage] = [key]

    def turn(self, given, head, name="d1"):
        action = dict(id=name, stage="development", disposition="approved", head=head, inputHead=given, gateEvidence="e")
        record, line = narrow.decide(self.state, 5, self.task, action, self.repo, [self.packet(head=given)], head)
        action["narrow"] = record
        self.state["actions"][name] = action
        return action, record, line

    def standing(self, task, head):
        """The head whose reviews stand for `head` according to the journal's record, as the delivery gate asks it."""
        return narrow.reviewed_heads(self.state, 5, task, head) - {head} and next(iter(narrow.reviewed_heads(self.state, 5, task, head) - {head})) or None

    def accept(self, action):
        found = narrow.accept(self.state, 5, self.task, action)
        if found:
            self.task["narrow"] = found
        return found

    def test_a_sealed_narrow_correction_makes_the_reviews_of_the_base_stand_for_the_new_head(self):
        head = self.edit("a.py", 21, "fixed")
        action, record, line = self.turn(self.base, head)
        self.assertIn("narrow (2 lines in 1 threads' ranges): conformance and QA of %s stand" % self.base[:12], line)
        found = self.accept(action)
        self.assertEqual((found["base"], found["head"], found["rounds"], found["lines"]), (self.base, head, 1, 2))
        self.assertEqual(self.standing(self.task, head), self.base)
        self.assertEqual(narrow.reviewed_heads(self.state, 5, self.task, head), {head, self.base})
        self.assertEqual(narrow.reviewed_heads(self.state, 5, self.task, "f" * 40), {"f" * 40})
        self.assertEqual(self.writes(), [])

    def test_a_forged_edited_or_replayed_record_is_not_believed(self):
        head = self.edit("a.py", 21, "fixed")
        action, record, line = self.turn(self.base, head)
        self.accept(action)
        for name, tamper in (("lines", lambda t: t["narrow"]["entries"][0].update(lines=1)),
                             ("head", lambda t: t["narrow"].update(head="e" * 40)),
                             ("base", lambda t: t["narrow"].update(base="d" * 40)),
                             ("rounds", lambda t: t["narrow"].update(rounds=4)),
                             ("digest", lambda t: t["narrow"]["entries"][0].update(digest="0" * 64))):
            with self.subTest(name):
                forged = copy.deepcopy(self.task)
                tamper(forged)
                self.assertIsNone(self.standing(forged, head))
        loose = dict(action, narrow=dict(record, lines=1))
        self.assertIsNone(narrow.accept(self.state, 5, dict(self.task, narrow=None), loose))
        self.assertIsNone(narrow.accept(self.state, 5, dict(self.task, narrow=None), dict(action, disposition="rejected")))
        self.assertIsNone(narrow.accept(self.state, 5, dict(self.task, narrow=None), dict(action, gateEvidence=None)))
        self.state["actions"]["r-qa"]["disposition"] = "rejected"                   # a review that was withdrawn
        self.assertIsNone(self.standing(self.task, head))

    def test_corrections_stack_three_deep_within_one_hundred_lines_and_the_fourth_is_reviewed_in_full(self):
        given = self.base
        for n in range(3):
            head = self.edit("a.py", 20 + (n % 2), "round %d" % n, "r%d" % n)
            action, record, line = self.turn(given, head, "d%d" % n)
            self.assertIsNotNone(record, line)
            self.assertTrue(self.accept(action))
            given = head
        self.assertEqual((self.task["narrow"]["rounds"], self.task["narrow"]["base"]), (3, self.base))
        self.assertEqual(self.standing(self.task, given), self.base)
        head = self.edit("a.py", 20, "round 4", "r4")
        action, record, line = self.turn(given, head, "d4")
        self.assertIsNone(record)
        self.assertIn("3 narrow corrections already stand on %s" % self.base[:12], line)

    def test_a_base_merge_that_changed_the_commented_file_is_not_narrow_and_one_that_did_not_is(self):
        git(self.repo, "checkout", "-q", "-b", "side", self.base)
        self.edit("b.py", 3, "elsewhere", "side")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "--no-ff", "-qm", "refresh", "side")
        merge = git(self.repo, "rev-parse", "HEAD")
        head = self.edit("a.py", 21, "fixed")
        action = dict(id="d1", stage="development", disposition="approved", head=head, inputHead=merge, gateEvidence="e")
        self.task["baseRefreshed"] = dict(merge=merge, head=self.base)
        record, line = narrow.decide(self.state, 5, self.task, action, self.repo, [self.packet(head=self.base)], head)
        self.assertIsNotNone(record, line)                                           # the merge left a.py as it was
        git(self.repo, "checkout", "-q", "-b", "side2", self.base)
        self.edit("a.py", 21, "changed upstream", "side2")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "reset", "-q", "--hard", self.base)
        git(self.repo, "merge", "--no-ff", "-qm", "refresh2", "side2")
        merge2 = git(self.repo, "rev-parse", "HEAD")
        head2 = self.edit("a.py", 21, "fixed again")
        self.task["baseRefreshed"] = dict(merge=merge2, head=self.base)
        action = dict(id="d2", stage="development", disposition="approved", head=head2, inputHead=merge2, gateEvidence="e")
        record, line = narrow.decide(self.state, 5, self.task, action, self.repo, [self.packet(head=self.base)], head2)
        self.assertIsNone(record)
        self.assertIn("the base refresh changed a file the comments are on: a.py", line)


if __name__ == "__main__":
    unittest.main()
