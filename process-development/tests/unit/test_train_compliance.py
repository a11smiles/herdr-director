"""A train merges nothing out of compliance.

A pull request whose metadata block lacks the data (no block, a field that says unknown, lines nobody is named for, a
security review that is owed) is kept out of the train inventory, so a train that carries it is assembled again
without it. The process first fills what the journal holds: the attribution notes of the Task's developer turns."""
from contextlib import nullcontext
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import unittest.mock

from kit.runtime import metadata_assessment, metadata_owners, promotion, train_candidates
import test_metadata_owners as blocks
import test_train_candidates

META = blocks.META


from launched import past_interpreter  # noqa: E402


def unattributed():
    """The block of a head none of whose retained lines has a note, as the validator measures it."""
    found = blocks.computed(blocks.GOOD)
    found["attribution"] = dict(found["attribution"], contributionBand="unknown", retained=dict(totalLines=40))
    value = blocks.block()
    value["attribution"]["contributionBand"] = "unknown"
    return META["block_failures"](value, found, blocks.SETTINGS)[0]


def out_of_compliance():
    """{what is missing: the validator's refusal lines for it}."""
    return {
        "no block": blocks.refusals("Text.\n\nLane: Standard\n"),
        "an unreadable block": blocks.refusals("Text.\n\nLane: Standard\n\n<!-- pr-metadata:\n{not json\n-->\n"),
        "risk level unknown": blocks.refusals(blocks.change("assessments.risk.level", "unknown")),
        "confidence level unknown": blocks.refusals(blocks.change("assessments.confidence.level", "unknown")),
        "risk assessor unknown": blocks.refusals(blocks.change("assessments.risk.assessor", "unknown")),
        "security review not recorded": blocks.refusals(blocks.rewritten("Text.\n\nLane: High\n", "R3", "R3"), "R3"),
        "contribution band unknown": blocks.refusals(blocks.change("attribution.contributionBand", "unknown")),
        "retained lines all unattributed": unattributed(),
    }


class OffTheTrain(unittest.TestCase):
    def inventory(self, replies):
        fixture = test_train_candidates.TrainCandidateTests()
        a, b = fixture.pull(9), fixture.pull(3)
        nodes = [fixture.task(1, [a], ["Ready at "+a["headRefOid"]]), fixture.task(2, [b], ["Ready at "+b["headRefOid"]])]
        board = dict(items=[dict(issue=node["number"], node=node["id"]) for node in nodes], project="P", status="Ready")
        measured = lambda binding, rows: train_candidates.security_owed(
            binding, rows, run=lambda args, **kw: replies[past_interpreter(args)[1]], checkout=lambda binding: nullcontext(dict(root=".")))
        out = io.StringIO()
        train_candidates.OWED_SAID.clear()
        with unittest.mock.patch("kit.runtime.train_candidates.status_queue", return_value=board), unittest.mock.patch("sys.stderr", out):
            for _ in range(2):
                ready = train_candidates.train_inventory(
                    fixture.binding, "Ready", read=unittest.mock.Mock(return_value=dict(data=dict(nodes=nodes))),
                    comments=lambda binding, pr, read: 0, metadata=measured)
        return fixture, a, ready, out.getvalue()

    def test_each_field_without_its_data_keeps_the_pull_request_off_and_a_built_train_is_assembled_without_it(self):
        valid = subprocess.CompletedProcess([], 0, "pr-metadata: #3's pr-metadata block is valid at x\n", "")
        cases = out_of_compliance()
        self.assertEqual(len(cases), 8)
        for what, lines in sorted(cases.items()):
            with self.subTest(missing=what):
                self.assertTrue(lines, what)
                report = "pr-metadata: #9's pr-metadata block is invalid at x:\n"+"".join("- %s\n" % line for line in lines)
                fixture, a, ready, said = self.inventory({"9": subprocess.CompletedProcess([], 1, report, ""), "3": valid})
                # the compliant pull request is unaffected; the other is off, once, with the field named
                self.assertEqual([row["pr"] for row in ready["candidates"]], [3])
                owed = "needs a completed security review" in lines[0]
                self.assertEqual(ready["excluded"], [dict(
                    issue=1, pr=9, head=a["headRefOid"], detail=lines[0],
                    reason="security-review-owed" if owed else "metadata-out-of-compliance")])
                self.assertEqual(said.count("PR #9 is held out of the train at %s: %s" % (a["headRefOid"][:12], lines[0])), 1)
                self.assertNotIn("PR #3", said)
                # a train built with it no longer matches the inventory: it is assembled again without the member
                members = [dict(pr=9, head=a["headRefOid"]), dict(pr=3, head="%040x" % 3)]
                binding = dict(fixture.binding, project=dict(train=dict(readyStatus="Ready")))
                self.assertTrue(promotion.left_inventory(binding, members, [9], lambda *_: ready))
                self.assertFalse(promotion.left_inventory(binding, members, [3], lambda *_: ready))

    def test_a_field_the_process_cannot_compute_goes_back_to_the_stage_that_owns_it(self):
        unknown = out_of_compliance()["confidence level unknown"]
        self.assertEqual(metadata_owners.owner(unknown), metadata_owners.PROCESS)
        member = dict(pr=9, head="a"*40, issue=1, reasons=unknown)
        preparation = dict(next="repair-included-metadata", invalidMetadata=[9], blockedMembers=[member])
        previous, out, repairs = {}, io.StringIO(), []
        metadata_owners.SAID.clear()
        with unittest.mock.patch("sys.stderr", out):
            for _ in range(metadata_owners.BOUND):
                previous = metadata_owners.settle({}, {}, {}, preparation, previous,
                                                  repair=lambda *a: repairs.append(1) or "invalid")
        self.assertEqual(len(repairs), metadata_owners.BOUND)       # the process tried on every pass first
        self.assertEqual(previous["next"], "drop-failed-member-checks")
        row = previous["failedMembers"]["9"]
        self.assertEqual((row["owner"], row["pr"], row["issue"]), ("qa", 9, 1))
        self.assertIn(unknown[0], row["message"])
        self.assertEqual(out.getvalue().count("Train member PR #9 is kept off the train: %s; returned to qa" % unknown[0]), 1)
        self.assertEqual(metadata_owners.STAGES[metadata_owners.kind(unattributed()[0])[0]], "development")


def git(cwd, *args):
    env = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=env).stdout.strip()


class FilledFromTheJournal(unittest.TestCase):
    """An open pull request made before the process recorded notes: no development turn is needed to name its lines."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        git(self.dir, "init", "-q", "--bare", "-b", "main", "origin.git")
        git(self.dir, "clone", "-q", "origin.git", "clone")
        self.clone = self.dir/"clone"
        self.commits = []
        for name in ("base", "first", "second"):
            (self.clone/name).write_text("a\nb\n")
            git(self.clone, "add", "-A")
            git(self.clone, "commit", "-qm", name)
            self.commits.append(git(self.clone, "rev-parse", "HEAD"))
        base, first, second = self.commits
        git(self.clone, "push", "-q", "origin", base+":refs/heads/main", second+":refs/pull/12/head")
        self.cfg = dict(targets=dict(development=dict(harness="claude", role="developer", model="model-5")))
        turn = lambda key, head, at: dict(id=key*64, issue=123, stage="development", status="settled", disposition="approved",
                                          head=head, settledAt=at, acknowledgedAt=1797685040)
        self.state = dict(tasks={"123": dict(started=dict(head=base))},
                          actions={"a": turn("a", first, 1), "b": turn("b", second, 2)})
        self.binding = dict(root=str(self.clone), branch="main", slug="o/n")

    def band(self):
        """The contribution band the validator's own code gives the pull request's commits from origin's notes."""
        base, first, second = self.commits
        view = self.dir/"view.git"
        __import__("shutil").rmtree(view, True)
        git(self.dir, "clone", "-q", "--bare", "origin.git", "view.git")
        if git(view, "ls-remote", "origin", "refs/notes/agent"):
            git(view, "fetch", "-q", "origin", "+refs/notes/agent:refs/notes/agent")
        here = os.getcwd()
        os.chdir(view)
        try:
            found = META["notes"](("refs/notes/agent",))
            authors = {commit: "t <t@t>" for commit in (first, second)}
            counts = {"first": {first: 2}, "second": {second: 2}}
            retained, _, _, counted = META["retained_from"](counts, authors, META["agent_commits"](authors, found, dict(agentAuthors=[])), False)
            return META["band"](retained["agentLines"], retained["humanLines"], counted)
        finally:
            os.chdir(here)

    def test_an_open_pull_request_becomes_compliant_without_a_development_turn(self):
        base, first, second = self.commits
        self.assertEqual(self.band(), "unknown")
        fenced = []
        noted = metadata_assessment.backfill_notes(self.cfg, self.state, self.binding, 12, second, 123, fence=lambda: fenced.append(1))
        self.assertEqual((noted, fenced), (2, [1]))
        self.assertEqual(self.band(), "100%")
        note = json.loads(git(self.dir/"origin.git", "notes", "--ref=agent", "show", first))
        self.assertEqual((note["recordedBy"], note["agent"]["role"], note["session"]["id"]), ("process", "developer", "process-turn-"+"a"*16))
        self.assertEqual(git(self.dir/"origin.git", "rev-parse", "refs/pull/12/head"), second)   # the head did not move
        # every commit has its note now: nothing more is recorded or pushed
        self.assertEqual(metadata_assessment.backfill_notes(self.cfg, self.state, self.binding, 12, second, 123,
                                                            fence=lambda: self.fail("pushed again")), 0)
        # the metadata repair runs it for the refusal that says nobody is named, and measures the block again
        line = unattributed()[0]
        reads = iter([dict(valid=False, current=True, evidence={}, validationReport="- "+line, attributionReport=""),
                      dict(valid=True, current=True, evidence={}, validationReport="", attributionReport="")])
        said = []
        outcome = metadata_assessment.repair_pull(
            self.cfg, self.state, self.binding, 12, second, 123, measure=lambda *a: next(reads), log=said.append,
            body=lambda binding, pr: "", backfill=lambda *a, **kw: 2)
        self.assertEqual((outcome, said), ("valid", ["PR #12 attribution recorded from the journal: 2 commit(s) of its developer "
                                                     "turns had no note"]))
        # a Task completing on such a head: its completion step names the lines the same way and writes the block
        said.clear()
        write = unittest.mock.Mock(side_effect=lambda binding, pr, head, assess, write=True: "new description")
        first = dict(valid=False, current=True, evidence=dict(risk=dict(floor="R1"), confidence=dict(ceiling="C3")),
                     validationReport="- "+line, attributionReport="")
        written = metadata_assessment.assess_task(
            dict(witness="/nowhere/head", targets={}), dict(actions={}, tasks={}), 123, self.binding, 12, second, first, "old",
            lambda: None, write=write, log=said.append, backfill=lambda *a, **kw: 2)
        self.assertIs(written, True)
        self.assertEqual([call.kwargs.get("write", True) for call in write.call_args_list], [False, True])
        self.assertEqual(said[0], "PR #12 attribution recorded from the journal: 2 commit(s) of its developer turns had no note")
        # a Task whose journal records no developer turn: the field stays unknown, and is said to be development's
        said.clear()
        again = dict(valid=False, current=True, evidence={}, validationReport="- "+line, attributionReport="")
        outcome = metadata_assessment.repair_pull(
            dict(witness="/nowhere/head", targets={}), dict(actions={}, tasks={}), self.binding, 12, second, 123,
            measure=lambda *a: again, log=said.append, body=lambda binding, pr: "same",
            write=lambda binding, pr, head, assess, write=True: "same")
        self.assertEqual(outcome, "incomplete")
        self.assertEqual(len(said), 1)
        self.assertTrue(said[0].startswith("PR #12 is kept off the train: "+line), said)
        self.assertIn("development supplies it", said[0])


class RecomputedBand(unittest.TestCase):
    """A band known and wrong: some commits of the Task's developer turns carry notes and the rest carry none."""

    def setUp(self):
        metadata_assessment.RECORDED.clear()
        metadata_assessment.NOTICES.clear()
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        git(self.dir, "init", "-q", "--bare", "-b", "main", "origin.git")
        git(self.dir, "clone", "-q", "origin.git", "clone")
        self.clone = self.dir/"clone"
        self.cfg = dict(targets=dict(development=dict(harness="claude", role="developer", model="model-5")))
        self.binding = dict(root=str(self.clone), branch="main", slug="o/n")
        self.commits, self.sizes = [], {}

    def commit(self, name, lines):
        (self.clone/name).write_text("x\n"*lines)
        git(self.clone, "add", "-A")
        git(self.clone, "commit", "-qm", name)
        self.commits.append(git(self.clone, "rev-parse", "HEAD"))
        self.sizes[self.commits[-1]] = lines
        return self.commits[-1]

    def publish(self):
        git(self.clone, "push", "-q", "origin", self.commits[0]+":refs/heads/main", self.commits[-1]+":refs/pull/12/head")

    def worker_note(self, commit):
        value = json.dumps(dict(schemaVersion=1, agent=dict(role="developer", harness="codex", model="worker-model"),
                                session=dict(id="worker-session"), lines=dict(added=1, removed=0),
                                recordedAt="2026-01-01T00:00:00Z", recordedBy="worker"), sort_keys=True)
        git(self.clone, "notes", "--ref=agent", "add", "-m", value, commit)
        git(self.clone, "push", "-q", "origin", "refs/notes/agent")
        return value

    def turns(self, *heads, issue=123):
        return dict(tasks={str(issue): dict(started=dict(head=self.commits[0]))}, actions={
            "t%d" % n: dict(id=str(n)*64, issue=issue, stage="development", status="settled", disposition="approved",
                            head=head, settledAt=n, acknowledgedAt=1797685040) for n, head in enumerate(heads, 1)})

    def band(self):
        """The contribution band the validator's own code gives the commits after the first, from origin's notes."""
        view = self.dir/"view.git"
        __import__("shutil").rmtree(view, True)
        git(self.dir, "clone", "-q", "--bare", "origin.git", "view.git")
        if git(view, "ls-remote", "origin", "refs/notes/agent"):
            git(view, "fetch", "-q", "origin", "+refs/notes/agent:refs/notes/agent")
        here = os.getcwd()
        os.chdir(view)
        try:
            found = META["notes"](("refs/notes/agent",))
            rest = self.commits[1:]
            authors = {commit: "t <t@t>" for commit in rest}
            counts = {str(n): {commit: self.sizes[commit]} for n, commit in enumerate(rest)}
            retained, _, _, counted = META["retained_from"](counts, authors, META["agent_commits"](authors, found, dict(agentAuthors=[])), False)
            return META["band"](retained["agentLines"], retained["humanLines"], counted)
        finally:
            os.chdir(here)

    def notes(self):
        return git(self.dir/"origin.git", "notes", "--ref=agent", "list") if git(self.dir/"origin.git", "for-each-ref", "refs/notes/agent") else ""

    def inventory(self):
        return dict(candidates=[dict(pr=12, head=self.commits[-1], created="2026-01-01T00:00:00Z", issues=[123])], excluded=[])

    def test_a_known_band_made_from_partial_notes_is_recomputed_and_the_pull_request_rides_again(self):
        base = self.commit("base", 1)
        first, second, third = self.commit("first", 1), self.commit("second", 5), self.commit("third", 5)
        self.publish()
        self.worker_note(first)
        state = self.turns(first, third)
        self.assertEqual(self.band(), "1-24%")           # known, and wrong: the process's own commits count as human
        said = []
        held = metadata_assessment.without_unrecorded(self.cfg, state, self.binding, self.inventory(), log=said.append)
        self.assertEqual(held["candidates"], [])
        self.assertEqual(held["excluded"], [dict(issue=123, pr=12, head=third, detail="attribution not yet recorded for 2 developer commits",
                                                 reason="metadata-out-of-compliance")])
        self.assertEqual(len(said), 1)
        self.assertEqual(metadata_owners.kind(held["excluded"][0]["detail"])[1], metadata_owners.PROCESS)
        self.assertEqual(len(self.notes().splitlines()), 1)      # checking records and pushes nothing
        # the metadata repair records them whatever the band says, and measures the block again
        reads = iter([dict(valid=True, current=True, evidence={}, validationReport="", attributionReport=""),
                      dict(valid=True, current=True, evidence={}, validationReport="", attributionReport="")])
        fenced, logged = [], []
        outcome = metadata_assessment.repair_pull(
            self.cfg, state, self.binding, 12, third, 123, measure=lambda *a: next(reads), log=logged.append,
            body=lambda binding, pr: "", fence=lambda: fenced.append(1))
        self.assertEqual((outcome, fenced), ("valid", [1]))
        self.assertEqual(logged, ["PR #12 attribution recorded from the journal: 2 commit(s) of its developer turns had no note"])
        self.assertEqual(len(self.notes().splitlines()), 3)
        self.assertEqual(self.band(), "100%")
        again = metadata_assessment.without_unrecorded(self.cfg, state, self.binding, self.inventory(), log=said.append)
        self.assertEqual([row["pr"] for row in again["candidates"]], [12])
        # a second pass finds nothing to record, pushes nothing and says nothing, with or without what it remembers
        before = git(self.dir/"origin.git", "rev-parse", "refs/notes/agent")
        for _ in range(2):
            metadata_assessment.RECORDED.clear()
            reads = iter([dict(valid=True, current=True, evidence={}, validationReport="", attributionReport="")])
            self.assertEqual(metadata_assessment.repair_pull(
                self.cfg, state, self.binding, 12, third, 123, measure=lambda *a: next(reads), log=logged.append,
                body=lambda binding, pr: "", fence=lambda: self.fail("pushed again")), "valid")
        self.assertEqual((git(self.dir/"origin.git", "rev-parse", "refs/notes/agent"), len(logged)), (before, 1))

    def test_genuinely_human_commits_stay_compliant_and_untouched(self):
        self.commit("base", 1)
        human = self.commit("human", 5)
        self.publish()
        for state in (dict(tasks={}, actions={}), self.turns("f"*40), self.turns(human, issue=456)):
            held = metadata_assessment.without_unrecorded(self.cfg, state, self.binding, self.inventory(),
                                                          log=lambda line: self.fail(line))
            self.assertEqual(held, self.inventory())
        self.assertEqual(metadata_assessment.unrecorded(self.cfg, self.turns("f"*40), self.binding, 12, human, 123), 0)
        self.assertEqual((self.notes(), self.band()), ("", "unknown"))

    def test_a_note_a_worker_wrote_is_never_replaced(self):
        self.commit("base", 1)
        first, second = self.commit("first", 1), self.commit("second", 5)
        self.publish()
        written = self.worker_note(second)
        state = self.turns(second)
        self.assertEqual(metadata_assessment.unrecorded(self.cfg, state, self.binding, 12, second, 123), 1)
        self.assertEqual(metadata_assessment.backfill_notes(self.cfg, state, self.binding, 12, second, 123), 1)
        self.assertEqual(git(self.dir/"origin.git", "notes", "--ref=agent", "show", second), written)
        self.assertEqual(json.loads(git(self.dir/"origin.git", "notes", "--ref=agent", "show", first))["recordedBy"], "process")


if __name__ == "__main__":
    unittest.main()
