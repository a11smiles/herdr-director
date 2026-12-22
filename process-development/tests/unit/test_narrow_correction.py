"""A correction that changes only the lines its review comments pointed at keeps the conformance and QA approvals of the
head it corrects (narrow_correction): the exact test, the record, and what the validators accept."""
import runtime_loaded  # noqa: F401
import copy
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from kit.runtime import narrow_correction as nc
from kit.runtime import workflow, metadata_assessment
from kit.runtime.dispatch import Refused
from kit.runtime import worker_receipts

ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
ENV.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")


def git(repo, *args, data=None):
    done = subprocess.run(["git", "-C", str(repo), *args], env=ENV, capture_output=True, input=data, check=True)
    return done.stdout.decode().strip()


def lines(n=60, mark=""):
    return "".join(f"line {i}{mark if i == 30 else ''}\n" for i in range(1, n + 1))


class Repo:
    """A repository with a.py (60 lines), b.py, tests/test_a.py and a lock file at the base commit."""

    def __init__(self, root):
        self.root = Path(root) / "r"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        for name, text in (("a.py", lines()), ("b.py", lines()), ("tests/test_a.py", lines()), ("pkg.lock", "x\n")):
            self.write(name, text)
        self.base = self.commit("base")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def edit(self, name, number, text="changed"):
        rows = (self.root / name).read_text().splitlines(True)
        rows[number - 1] = text + "\n"
        self.write(name, "".join(rows))


def packet(*threads, head=None, **extra):
    return dict(dict(gate="threads", checks=[], mapped=True, head=head, threads=[dict(
        dict(thread=f"T{i}", path="a.py", line=30, side="RIGHT", author="copilot-pull-request-reviewer", body="x"), **row) for i, row in enumerate(threads, 1)]), **extra)


class Measure(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Repo(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def reason(self, packets, **kw):
        head = git(self.repo.root, "rev-parse", "HEAD")
        try:
            nc.measure(self.repo.root, kw.get("base", self.repo.base), head, packets)
        except nc.NotNarrow as error:
            return str(error)
        return None

    def test_hunks_within_a_comment_range_are_narrow(self):
        self.repo.edit("a.py", 32)
        self.repo.commit("fix")
        found = nc.measure(self.repo.root, self.repo.base, git(self.repo.root, "rev-parse", "HEAD"), [packet({})])
        self.assertEqual((found["lines"], found["files"], found["threads"]), (2, ["a.py"], ["T1"]))

    def test_the_margin_is_three_lines_and_a_multi_line_range_counts(self):
        cases = ((33, None), (34, "outside"), (27, None), (26, "outside"))
        for number, expected in cases:
            with self.subTest(line=number):
                self.repo.edit("a.py", number)
                self.repo.commit(f"fix {number}")
                got = self.reason([packet({})], base=git(self.repo.root, "rev-parse", "HEAD~1"))
                self.assertEqual(got is None, expected is None, got)
        self.repo.edit("a.py", 10)
        self.repo.commit("fix 10")
        self.assertIsNone(self.reason([packet({"start": 8, "line": 12})], base=git(self.repo.root, "rev-parse", "HEAD~1")))

    def test_every_other_shape_takes_the_full_review(self):
        def done(name, make, packets=None):
            repo = Repo(tempfile.mkdtemp(dir=self.tmp.name))
            self.repo = repo
            make(repo)
            repo.commit(name)
            return self.reason(packets or [packet({})])
        cases = {
            "outside every comment's lines": lambda r: r.edit("a.py", 5),
            "no comment of the round is on": lambda r: r.edit("b.py", 30),
            "file added": lambda r: (r.edit("a.py", 30), r.write("new.py", "x\n")),
            "file deleted": lambda r: (r.edit("a.py", 30), (r.root / "b.py").unlink()),
            "renamed": lambda r: (r.edit("a.py", 30), git(r.root, "mv", "b.py", "c.py")),
            "mode": lambda r: (r.edit("a.py", 30), (r.root / "a.py").chmod(0o755)),
            "lock": lambda r: (r.write("pkg.lock", "y\n")),
            "over": lambda r: r.write("a.py", "".join(f"new {i}\n" for i in range(1, 26)) + "".join(
                f"line {i}\n" for i in range(26, 61))),
            "test change that removes": lambda r: r.write("tests/test_a.py", lines().replace("line 30\n", "")),
        }
        for want, make in cases.items():
            with self.subTest(want=want):
                packets = [packet({}, {"path": "tests/test_a.py"}, {"path": "pkg.lock"}, {"path": "new.py"}, {"path": "b.py"})] \
                    if want in ("test change that removes", "lock", "file deleted", "renamed") else \
                    [packet({"start": 1, "line": 60})] if want == "over" else None
                got = done(want, make, packets)
                self.assertIsNotNone(got, want)
                self.assertIn(want.split()[0], got.replace("a test change that is not only added lines", "test change that removes"))

    def test_a_round_that_is_not_only_comments_or_has_no_current_line_is_not_narrow(self):
        self.repo.edit("a.py", 30)
        self.repo.commit("fix")
        for name, packets in (("checks", [packet({}, checks=[{"name": "ci"}])]), ("unmapped", [packet({}, mapped=False)]),
                              ("outdated", [packet({"outdated": True})]), ("no line", [packet({"line": None})]),
                              ("train", [packet({"train": {"pr": 9}})]), ("missing", [None])):
            with self.subTest(name):
                self.assertIsNotNone(self.reason(packets))

    def test_a_merge_commit_in_the_correction_is_not_narrow(self):
        self.repo.edit("a.py", 30)
        side = self.repo.commit("fix")
        git(self.repo.root, "checkout", "-q", "-b", "other", self.repo.base)
        self.repo.edit("b.py", 1)
        self.repo.commit("other")
        git(self.repo.root, "merge", "-q", "--no-ff", "-m", "merge", side)
        self.assertIn("merge", self.reason([packet({})]))


def hand_off(state, action, report):
    return getattr(worker_receipts, "verify_pr_handoff")(state, action, report)


def holds(state, stage, task):
    return workflow.held_receipt(state, 7, stage, task)


def receipt(stage, head, plan="P", **row):
    return dict(dict(stage=stage, issue=7, status="settled", disposition="approved", inputHead=head, plan=plan, texts=None,
                     id=f"{stage}-{head[:3]}"), **row)


def world(approved, **task):
    actions = {}
    for stage in ("conformance", "qa"):
        row = receipt(stage, approved)
        actions[row["id"]] = row
    return dict(actions=actions, stages={"7/conformance": [f"conformance-{approved[:3]}"], "7/qa": [f"qa-{approved[:3]}"]},
                tasks={"7": dict(dict(approvedPlan="P", textDigest=None, stage="development", artifact=None), **task)})


class Decide(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Repo(self.tmp.name)
        self.head = self.repo.base
        self.state = world(self.head)
        self.task = self.state["tasks"]["7"]

    def tearDown(self):
        self.tmp.cleanup()

    def correct(self, number, packets=None, given=None, action_id="d1"):
        given = given or git(self.repo.root, "rev-parse", "HEAD")
        self.repo.edit("a.py", number, f"c{number}")
        head = self.repo.commit(f"fix {number}")
        action = dict(id=action_id, issue=7, stage="development", disposition="approved", gateEvidence="g", inputHead=given,
                      head=head)
        entry, line = nc.decide(self.state, 7, self.task, action, self.repo.root, packets or [packet({}, head=given)], head)
        if entry:
            action["narrow"] = entry
        return action, entry, line

    def settle(self, action):
        self.state["actions"][action["id"]] = action
        record = nc.accept(self.state, 7, self.task, action)
        if record:
            self.task["narrow"] = record
            self.task["artifact"] = action["id"]
        return record

    def test_a_narrow_correction_is_recorded_with_its_log_line(self):
        action, entry, line = self.correct(31)
        self.assertEqual(line, f"Task #7 correction {action['head'][:12]}: narrow (2 lines in 1 threads' ranges): "
                               f"conformance and QA of {self.head[:12]} stand")
        record = self.settle(action)
        self.assertEqual((record["base"], record["head"], record["rounds"], record["lines"]),
                         (self.head, action["head"], 1, 2))

    def test_without_both_approvals_the_full_review_runs(self):
        del self.state["actions"]["qa-" + self.head[:3]]
        self.state["stages"]["7/qa"] = []
        _, entry, line = self.correct(31)
        self.assertIsNone(entry)
        self.assertIn("not narrow (no head with both conformance and QA approved): full review", line)

    def test_a_second_narrow_correction_stacks_on_the_first_and_the_stack_is_bounded(self):
        first, _, _ = self.correct(31)
        self.settle(first)
        second, entry, line = self.correct(30, action_id="d2")
        self.assertIn("conformance and QA of " + self.head[:12] + " stand", line)
        record = self.settle(second)
        self.assertEqual((record["rounds"], record["lines"], len(record["entries"])), (2, 4, 2))
        third, _, _ = self.correct(29, action_id="d3")
        self.assertEqual(self.settle(third)["rounds"], 3)
        _, entry, line = self.correct(28, action_id="d4")
        self.assertIsNone(entry)
        self.assertIn("3 narrow corrections already stand", line)

    def test_the_total_of_stacked_lines_is_bounded(self):
        self.task["narrow"] = dict(base=self.head, head=self.head, rounds=0, lines=0, entries=[])
        first, _, _ = self.correct(31)
        self.settle(first)
        self.task["narrow"]["lines"] = nc.TOTAL_LINES - 1
        self.task["narrow"]["entries"][0]["lines"] = nc.TOTAL_LINES - 1
        self.task["narrow"]["entries"][0]["digest"] = nc.seal(self.task["narrow"]["entries"][0])
        _, entry, line = self.correct(30, action_id="d2")
        self.assertIsNone(entry)
        self.assertIn("over", line)

    def test_a_correction_that_starts_on_a_base_refresh_is_reviewed_in_full(self):
        git(self.repo.root, "checkout", "-q", "-b", "main2", self.head)
        self.repo.edit("b.py", 1, "from main")
        main = self.repo.commit("main moves")
        git(self.repo.root, "checkout", "-q", "-b", "task", self.head)
        git(self.repo.root, "merge", "-q", "--no-ff", "-m", "refresh", main)
        merge = git(self.repo.root, "rev-parse", "HEAD")
        self.task["baseRefreshed"] = dict(head=self.head, merge=merge)
        _, entry, line = self.correct(31, given=merge)
        self.assertIsNone(entry)
        self.assertIn("starts on a base refresh", line)


class Record(unittest.TestCase):
    """The recorded case is the only one the validators accept."""
    A, B, C = "a" * 40, "b" * 40, "c" * 40

    def narrow(self, head=None, base=None):
        entry = dict(prior=base or self.A, start=base or self.A, head=head or self.B, lines=2, files=["a.py"],
                     hunks=[["a.py", 31, 1, 31, 1]], threads=["T1"], action="d1")
        entry["digest"] = nc.seal(entry)
        return dict(base=base or self.A, head=head or self.B, rounds=1, lines=2, entries=[entry])

    def state(self, **task):
        state = world(self.A)
        state["tasks"]["7"].update(task)
        return state

    def test_a_sealed_record_stands_for_its_head_only(self):
        state = self.state(narrow=self.narrow())
        task = state["tasks"]["7"]
        self.assertTrue(nc.stands(state, 7, task, self.A, self.B))
        self.assertTrue(nc.stands(state, 7, task, self.A, self.A))
        self.assertFalse(nc.stands(state, 7, task, self.A, self.C))
        self.assertFalse(nc.stands(state, 7, task, self.C, self.B))

    def test_a_forged_or_mismatched_record_is_rejected(self):
        for name, change in (("hunk", lambda r: r["entries"][0].update(hunks=[["a.py", 1, 1, 1, 1]])),
                             ("lines", lambda r: r.update(lines=1)), ("rounds", lambda r: r.update(rounds=2)),
                             ("prior", lambda r: r["entries"][0].update(prior=self.C)),
                             ("stack", lambda r: r.update(rounds=nc.STACK + 1)),
                             ("head", lambda r: r.update(head=self.C))):
            with self.subTest(name):
                record = self.narrow()
                change(record)
                state = self.state(narrow=record)
                self.assertFalse(nc.stands(state, 7, state["tasks"]["7"], self.A, self.B))

    def two(self, first, second, total=100):
        entries, prior = [], self.A
        for head, lines in ((self.B, first), (self.C, second)):
            entry = dict(prior=prior, start=prior, head=head, lines=lines, files=["a.py"], hunks=[["a.py", 31, 1, 31, 1]],
                         threads=["T1"], action="d1")
            entry["digest"] = nc.seal(entry)
            entries.append(entry)
            prior = head
        return dict(base=self.A, head=self.C, rounds=2, lines=total, entries=entries)

    def test_a_line_count_is_a_nonnegative_integer_before_it_is_added(self):
        state = self.state(narrow=self.two(2, 3, 5))
        self.assertIsNotNone(nc.valid(state, 7, state["tasks"]["7"], self.C))
        for name, first, second in (("negative offset", 101, -1), ("bool", True, 1), ("float", 1.0, 1), ("string", "1", 1)):
            with self.subTest(name):
                state = self.state(narrow=self.two(first, second))
                self.assertIsNone(nc.valid(state, 7, state["tasks"]["7"], self.C))

    def test_the_approvals_of_the_base_must_still_hold(self):
        state = self.state(narrow=self.narrow(), disputedReview=dict(stage="qa", head=self.A))
        self.assertIsNone(nc.valid(state, 7, state["tasks"]["7"], self.B))
        state = self.state(narrow=self.narrow(), unverifiedChecks=[dict(receipt="x", head=self.A)])
        self.assertIsNone(nc.valid(state, 7, state["tasks"]["7"], self.B))

    def test_accept_refuses_a_turn_whose_entry_does_not_match_it(self):
        state = self.state()
        task = state["tasks"]["7"]
        entry = self.narrow()["entries"][0]
        action = dict(id="d1", issue=7, stage="development", disposition="approved", gateEvidence="g", inputHead=self.A, head=self.B,
                      narrow=dict(entry, base=self.A))
        self.assertEqual(nc.accept(state, 7, task, action)["base"], self.A)
        for name, bad in (("head", dict(action, head=self.C)), ("start", dict(action, inputHead=self.C)),
                          ("digest", dict(action, narrow=dict(entry, base=self.A, lines=1))),
                          ("base", dict(action, narrow=dict(entry, base=self.C))), ("no gate", dict(action, gateEvidence=None))):
            with self.subTest(name):
                self.assertIsNone(nc.accept(state, 7, task, bad))

    def test_the_handoff_validator_accepts_the_recorded_case_and_nothing_else(self):
        state = self.state(narrow=self.narrow())
        state["actions"]["qa-" + self.A[:3]]["assessment"] = "qadigest"
        state["tasks"]["7"]["qaReceipt"] = "qa-" + self.A[:3]
        action = dict(issue=7, inputHead=self.B)
        report = dict(issue=7, head=self.B, qa="qadigest", branch="task-7", title="[t] x", body="b")
        hand_off(state, action, report)
        for name, edit in (("other head", lambda s, a: a.update(inputHead=self.C)),
                           ("forged", lambda s, a: s["tasks"]["7"]["narrow"]["entries"][0].update(lines=1)),
                           ("none", lambda s, a: s["tasks"]["7"].pop("narrow"))):
            with self.subTest(name):
                bad_state, bad_action = copy.deepcopy(state), copy.deepcopy(action)
                edit(bad_state, bad_action)
                with self.assertRaises(Refused):
                    hand_off(bad_state, bad_action, dict(report, head=bad_action["inputHead"]))


class Judged(unittest.TestCase):
    """The settlement of a developer head records the decision on the turn, from the packets it was sent."""

    def test_the_turn_carries_the_decision_and_its_log_line(self):
        from unittest import mock
        from kit.runtime import worker_receipts
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Repo(tmp.name)
        area = Path(tmp.name) / "area"
        area.mkdir()
        repo.edit("a.py", 31)
        head = repo.commit("fix")
        os.rename(repo.root, area / f"verified-{head}.git")
        state = world(repo.base)
        action = dict(id="d1", issue=7, stage="development", gateEvidence="g", inputHead=repo.base)
        body = __import__("json").dumps(packet({}, head=repo.base)).encode()
        said = []
        with mock.patch.object(worker_receipts, "read_plan", lambda *a: body), \
                mock.patch.object(worker_receipts, "witness_area", lambda cfg, suffix: Path(tmp.name)), \
                mock.patch.object(nc, "say", said.append):
            worker_receipts.judge_correction({}, area, state, action, head)
            worker_receipts.judge_correction({}, area, state, action, head)
        self.assertEqual(action["narrowFor"], head)
        self.assertEqual(action["narrow"]["base"], repo.base)
        self.assertEqual(len(said), 2)
        self.assertIn("narrow (2 lines in 1 threads' ranges)", said[0])


class Routing(unittest.TestCase):
    A, B = Record.A, Record.B

    def settled(self, narrow):
        state = world(self.A)
        task = state["tasks"]["7"]
        task.update(correction="digest", resolved=[], rechecks={}, publication=dict(pr=1, head=self.A), artifact="d1",
                    gateCorrection=dict(head=self.A, digest="digest"))
        state["actions"]["d1"] = dict(id="d1", issue=7, stage="development", status="settled", disposition="approved",
                                      inputHead=self.A, head=self.B, gateEvidence="digest")
        workflow.close_correction(task, "d1", Record().narrow() if narrow else None)
        return state, task

    def test_a_narrow_correction_owes_only_the_completion_check(self):
        state, task = self.settled(True)
        self.assertEqual(task["rechecks"], {"completion": "d1"})
        self.assertIsNotNone(holds(state, "conformance", task))
        self.assertIsNotNone(holds(state, "qa", task))
        self.assertIsNone(workflow.owed_recheck(state, 7, task, "qa"))
        self.assertIsNone(holds(state, "completion", task))

    def test_any_other_correction_is_reviewed_again_exactly_as_before(self):
        state, task = self.settled(False)
        self.assertEqual(task["rechecks"], {"conformance": "d1", "qa": "d1", "completion": "d1"})
        self.assertIsNone(holds(state, "conformance", task))
        self.assertEqual(workflow.owed_recheck(state, 7, task, "qa"), "d1")

    def test_the_block_names_the_head_the_reviewers_saw(self):
        state, task = self.settled(True)
        self.assertEqual(sorted(metadata_assessment.approvals(state, 7, self.B)), ["conformance", "qa"])
        self.assertIn("not this head", nc.limitation(task["narrow"]))
        self.assertIn(self.A[:12], nc.limitation(task["narrow"]))


if __name__ == "__main__":
    unittest.main()
