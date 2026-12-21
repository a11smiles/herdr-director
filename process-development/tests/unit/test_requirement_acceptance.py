import contextlib
import io
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import requirement_acceptance as ra
from kit.runtime import settings
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.task_create import create_task, marked
from test_effects import MemoryStore

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
REQUIREMENT = """### Outcome
Logo assets exist.

### Acceptance criteria
- [ ] 1. The SVG logo is in assets
- [ ] 2. The PNG logo is in assets
- [ ] 3. The favicon is in assets
- [ ] 4. The brand page shows the logo
"""
IDENTITY = "a" * 64


def gap_body(n):
    return ("### Outcome\nCriterion %d is met.\n\n### Acceptance criteria\n\n- [ ] 1. Given the built site, when read, then criterion %d holds." % (n, n))


def report(verdicts):
    rows = []
    for n, verdict in enumerate(verdicts, 1):
        row = dict(number=n, verdict=verdict)
        if verdict == "satisfied":
            row["citation"] = "assets/logo-%d.svg" % n
        else:
            row.update(reason="missing", task=dict(title="Provide asset %d" % n, body=gap_body(n)))
        rows.append(row)
    return dict(requirement=136, identity=IDENTITY, criteria=rows)


def packet(criteria=4, ticked=False):
    return dict(project="r", requirement=dict(number=136, title="Logo assets",
                criteria=[dict(number=n, text="c%d" % n, ticked=ticked) for n in range(1, criteria + 1)]),
                tasks=[dict(number=350, title="t", mergedHead="b" * 40, criteria=[])], defaultHead="c" * 40, identity=IDENTITY)


class CriteriaAcceptTests(unittest.TestCase):
    def setUp(self):
        self.c = runpy.run_path(str(SCRIPTS / "criteria.py"))

    def test_all_satisfied_ticks_every_criterion_and_the_check_passes(self):
        body, ticked = self.c["accept"](REQUIREMENT, report(["satisfied"] * 4))
        self.assertEqual(ticked, [1, 2, 3, 4])
        self.assertEqual(self.c["requirement_problems"](body), [])
        self.assertEqual(self.c["ledger"](body)["1"]["by"], "requirement-acceptance")

    def test_a_gap_leaves_its_box_open_and_the_check_names_it(self):
        body, ticked = self.c["accept"](REQUIREMENT, report(["satisfied", "not-satisfied", "satisfied", "satisfied"]))
        self.assertEqual(ticked, [1, 3, 4])
        self.assertEqual(len(self.c["requirement_problems"](body)), 1)
        self.assertIn("criterion 2 isn't ticked", self.c["requirement_problems"](body)[0])

    def test_only_the_acceptance_review_ticks_a_requirement(self):
        done, _ = self.c["accept"](REQUIREMENT, report(["satisfied"] * 4))
        qa = self.c["tick"](REQUIREMENT, 1, "qa-analyst", "e")
        self.assertIn("not by the acceptance review", self.c["requirement_problems"](qa)[0])
        self.assertEqual(self.c["requirement_problems"](done), [])
        with self.assertRaises(self.c["Refusal"]):
            self.c["accept"](REQUIREMENT, dict(criteria=[dict(number=n, verdict="satisfied") for n in range(1, 5)]))


class VerifyAcceptanceTests(unittest.TestCase):
    def test_a_complete_review_passes(self):
        ra.verify_acceptance(packet(), dict(cause="accept/x"), report(["satisfied", "not-satisfied", "cannot-verify", "satisfied"]), "approved")

    def test_a_gap_needs_a_task_that_names_its_criterion(self):
        bad = report(["satisfied", "not-satisfied", "satisfied", "satisfied"])
        bad["criteria"][1]["task"]["body"] = gap_body(3)
        with self.assertRaisesRegex(Refused, "must name 'criterion 2'"):
            ra.verify_acceptance(packet(), dict(cause="accept/x"), bad, "approved")
        bad["criteria"][1].pop("task")
        with self.assertRaisesRegex(Refused, "give task"):
            ra.verify_acceptance(packet(), dict(cause="accept/x"), bad, "approved")

    def test_a_satisfied_row_needs_a_citation_and_the_confirmation_needs_every_tick(self):
        bad = report(["satisfied"] * 4)
        bad["criteria"][0].pop("citation")
        with self.assertRaisesRegex(Refused, "cite the file"):
            ra.verify_acceptance(packet(), dict(cause="accept/x"), bad, "approved")
        confirm = dict(requirement=136, identity=IDENTITY, confirmed=True, criteria=[dict(number=n, evidence="e") for n in range(1, 5)])
        with self.assertRaisesRegex(Refused, "not ticked"):
            ra.verify_acceptance(packet(), dict(cause="done/x"), confirm, "approved")
        ra.verify_acceptance(packet(ticked=True), dict(cause="done/x"), confirm, "approved")


class StepTests(unittest.TestCase):
    """The #136 shape: one closed Task, four unticked criteria."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = dict(machine="m", witness=tmp.name + "/head")
        self.db = MemoryStore()
        self.db.state.update(owner=dict(machine="m"), actions={}, stages={})
        self.binding = dict(slug="r")
        self.sent = []
        self.said = io.StringIO()
        self.body = REQUIREMENT
        self.packet = packet()
        self.filed = []
        self.marked = []
        for p in (patch.object(ra, "send", self.send), patch.object(ra, "observe", lambda *a, **k: self.packet)):
            p.start()
            self.addCleanup(p.stop)

    def send(self, cfg, store, binding, enabled, capacity, state, number, pack, cause, brief, *, sender=None):
        self.sent.append(cause)
        _, live = store.read()
        live["actions"][cause] = dict(id=cause, stage=ra.STAGE, cause=cause, status="reserved", issue=number)
        store.append(*[store.tip, live])

    def settle(self, cause, rep):
        digest = save_bytes(Path(self.cfg["witness"]).with_suffix(ra.ARCHIVE), json.dumps(rep).encode())
        _, live = self.db.read()
        live["actions"][cause].update(status="settled", assessment=digest)
        self.db.append(self.db.tip, live)

    def apply(self, *a, **k):
        crit = runpy.run_path(str(SCRIPTS / "criteria.py"))
        self.body, ticked = crit["accept"](self.body, a[6])
        self.filed = [400 + r["number"] for r in a[6]["criteria"] if r["verdict"] != "satisfied"]
        return self.filed

    def step(self, now=1000):
        return ra.step(self.cfg, self.db, self.binding, lambda: True, None, 136, read=Mock(), clock=lambda: now, out=self.said,
                       applier=self.apply, marker=lambda b, n: self.marked.append(n))

    def test_all_satisfied_ticks_four_accepts_and_has_the_analyst_mark_it_done(self):
        self.assertEqual(self.step(), "turn")
        cause = "accept/" + IDENTITY
        self.assertEqual(self.sent, [cause])
        self.settle(cause, report(["satisfied"] * 4))
        self.assertEqual(self.step(), "reviewed")
        self.assertEqual(self.db.state["acceptance"]["136"]["status"], "marking")
        self.packet = packet(ticked=True)
        self.assertEqual(self.step(), "turn")
        self.assertEqual(self.sent[-1], "done/" + IDENTITY)
        self.settle("done/" + IDENTITY, dict(requirement=136, identity=IDENTITY, confirmed=True,
                                              criteria=[dict(number=n, evidence="e") for n in range(1, 5)]))
        self.assertEqual(self.step(2000), "done")
        row = self.db.state["acceptance"]["136"]
        self.assertEqual((row["status"], row["markedBy"], self.marked), ("done", "business-analyst", [136]))
        self.assertTrue(row["markedAt"].startswith("1970"))

    def test_one_gap_keeps_the_requirement_open_files_its_task_and_runs_again_when_the_identity_moves(self):
        self.step()
        self.settle("accept/" + IDENTITY, report(["satisfied", "satisfied", "not-satisfied", "satisfied"]))
        self.assertEqual(self.step(), "reviewed")
        row = self.db.state["acceptance"]["136"]
        self.assertEqual((row["status"], row["gaps"], row["filedTasks"]), ("waiting-on-tasks", [3], [403]))
        self.assertEqual(self.marked, [])
        self.assertIsNone(self.step())
        self.assertEqual(len(self.sent), 1)
        self.packet = dict(packet(), identity="d" * 64)
        self.assertEqual(self.step(), "turn")
        self.assertEqual(self.sent[-1], "accept/" + "d" * 64)
        self.assertEqual(self.db.state["acceptance"]["136"]["history"][0]["status"], "waiting-on-tasks")

    def test_the_review_is_bounded_to_two_turns_per_identity_and_the_wait_shows_and_faults(self):
        self.step()
        self.settle("accept/" + IDENTITY, dict(requirement=136))  # settled with an assessment, but see below
        _, live = self.db.read()
        live["actions"]["accept/" + IDENTITY].pop("assessment")
        self.db.append(self.db.tip, live)
        self.assertEqual(self.step(), "turn")
        again = "accept/%s/again/1" % IDENTITY
        self.assertEqual(self.sent[-1], again)
        _, live = self.db.read()
        live["actions"][again]["status"] = "settled"
        self.db.append(self.db.tip, live)
        self.assertEqual(self.step(1500), "stuck")
        self.assertEqual(len(self.sent), 2)
        state = self.db.state
        self.assertEqual(state["acceptance"]["136"]["status"], "stuck")
        self.assertIn("acceptance fault", self.said.getvalue())
        self.assertEqual(ra.rows(state)[0]["place"], "requirement-acceptance")
        self.assertEqual(ra.faults(state, 1500), [])
        self.assertEqual(ra.faults(state, 1500 + ra.BOUND + 1)[0]["issue"], 136)

    def test_the_step_holds_no_team_seat(self):
        from kit.runtime.director import BESIDE_TEAMS
        self.assertIn(ra.STAGE, BESIDE_TEAMS)
        self.assertEqual(ra.rows({}), [])


class GapTaskTests(unittest.TestCase):
    """The owner's exception to the ten-Task limit, and only for an acceptance gap."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = dict(machine="m", witness=tmp.name + "/head")
        self.db = MemoryStore()
        self.db.state["owner"] = dict(machine="m", terminal="t")
        self.db.state["acceptance"] = {"90": dict(identity=IDENTITY, gaps=[2], status="waiting-on-tasks")}
        self.remote = {}
        self.spec = dict(title="gap", body="criteria", milestone="MVP", labels=["tools"], blockers=[])
        self.send = Mock(side_effect=lambda b, p, f, body: self.remote.update({body: 12}))

    def measure(self, binding, parent, *, adding):
        return dict(tasks=list(range(1, 11)), otherIteration=[], overLimit=True, ready=False, iteration="i1")

    def submit(self, **changes):
        return create_task(self.cfg, self.db, dict(slug="r"), 90, dict(self.spec, **changes), lambda: True, measure=self.measure,
                           prepare=Mock(return_value=(1, {})), send=self.send,
                           observe=lambda b, p, r: self.remote.get(marked(self.spec["body"], r["token"])))

    def test_the_eleventh_task_is_allowed_only_as_an_acceptance_gap_and_is_recorded(self):
        with self.assertRaisesRegex(Refused, "split Requirement"):
            self.submit()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.submit(acceptanceGap=dict(identity=IDENTITY, criterion=2))["number"], 12)
        row = self.db.state["acceptanceGapTasks"]["90"][0]
        self.assertEqual((row["cause"], row["identity"], row["criterion"]), ("acceptance-gap", IDENTITY, 2))
        self.assertIn("placed in its iteration although", err.getvalue())

    def test_a_gap_that_the_review_did_not_record_is_refused_and_still_counts_the_limit(self):
        with self.assertRaisesRegex(Refused, "not the one its review recorded"):
            self.submit(acceptanceGap=dict(identity=IDENTITY, criterion=3))
        with self.assertRaisesRegex(Refused, "invalid Task creation request"):
            self.submit(acceptanceGap=dict(identity="x", criterion=2))
        self.send.assert_not_called()

    def test_the_gap_task_is_never_pushed_out_by_the_iteration_limit(self):
        self.measure = lambda binding, parent, *, adding: dict(tasks=[1], otherIteration=[], overLimit=False, ready=False, iteration="i1")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.submit(acceptanceGap=dict(identity=IDENTITY, criterion=2))
        self.assertIn("its iteration is at its limit", err.getvalue())
        self.assertEqual(self.send.call_count, 1)


class PlacementTests(unittest.TestCase):
    def test_a_task_takes_its_requirements_iteration_whatever_the_room(self):
        ni = runpy.run_path(str(SCRIPTS / "new_issue.py"))
        self.assertIn("never refused for capacity", Path(SCRIPTS / "new_issue.py").read_text())
        self.assertTrue(callable(ni["create_requirement_task"]))


class IdentityAndSweepTests(unittest.TestCase):
    def test_identity_follows_the_criteria_text_and_the_merged_heads_not_the_ticks(self):
        crit = [dict(number=1, text="a  b", ticked=False)]
        base = ra.identity_of(crit, [dict(number=1, mergedHead="x")])
        self.assertEqual(base, ra.identity_of([dict(number=1, text="a b", ticked=True)], [dict(number=1, mergedHead="x")]))
        self.assertNotEqual(base, ra.identity_of([dict(number=1, text="a c")], [dict(number=1, mergedHead="x")]))
        self.assertNotEqual(base, ra.identity_of(crit, [dict(number=1, mergedHead="x"), dict(number=2, mergedHead="y")]))

    def test_merged_head_reads_the_landed_record(self):
        self.assertEqual(ra.merged_head({"landedTasks": {"5": {"record": {"mergeCommit": "abc"}}}}, 5), "abc")
        self.assertEqual(ra.merged_head({}, 5), "")

    def test_the_sweep_serves_the_oldest_first_a_few_at_a_time_and_waits_between_sweeps(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = MemoryStore()
        db.state.update(owner=dict(machine="m"), landedTasks={str(t): {} for t in (11, 12, 13, 14, 15)})
        parents = {11: 9, 12: 3, 13: 7, 14: 5, 15: 4}
        read = lambda args: dict(parent_issue_url="https://api.github.com/repos/r/issues/%d" % parents[int(args[1].rsplit("/", 1)[1])])
        seen, memory = [], {}
        def step(*a, **k):
            seen.append(a[5])
            return "turn"
        cfg = dict(machine="m", witness=tmp.name + "/h")
        with patch.object(ra, "step", step):
            self.assertEqual(ra.advance(cfg, db, dict(slug="r"), lambda: True, None, memory=memory, read=read, clock=lambda: 100), 3)
            self.assertEqual(ra.advance(cfg, db, dict(slug="r"), lambda: True, None, memory=memory, read=read, clock=lambda: 200), 0)
        self.assertEqual(seen, [3, 4, 5])


class ApplyReviewTests(unittest.TestCase):
    def test_ticks_comments_once_and_files_each_gap_as_an_acceptance_gap(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = MemoryStore()
        db.state.update(owner=dict(machine="m"))
        cfg = dict(machine="m", witness=tmp.name + "/h")
        body = [REQUIREMENT]
        comments, made = [], []
        read = lambda args: dict(body=body[0])
        pack = packet()
        pack["requirement"]["criteria"] = [dict(number=n, text=t, ticked=False) for n, t in enumerate(
            ["The SVG logo is in assets", "The PNG logo is in assets", "The favicon is in assets", "The brand page shows the logo"], 1)]
        verdict = report(["satisfied", "not-satisfied", "satisfied", "satisfied"])
        def filer(source, identity, spec, kind, parent, row, **kw):
            made.append((identity, kind, parent, kw["gap"], row["title"]))
            return 777
        with patch("kit.runtime.pull_review.review_checkout") as checkout:
            checkout.return_value.__enter__.return_value = dict(root="/x")
            args = (cfg, db, dict(slug="r"), lambda: True, 136, pack, verdict)
            kw = dict(read=read, write=lambda text: body.__setitem__(0, text), comment=comments.append, filer=filer,
                      find=lambda *a: None, context=dict(filing=dict(labels=["l"], milestone="m")))
            self.assertEqual(ra.apply_review(*args, **kw), [777])
            ra.apply_review(*args, **kw)
        crit = runpy.run_path(str(SCRIPTS / "criteria.py"))
        self.assertEqual([c["ticked"] for c in crit["parse"](body[0])], [True, False, True, True])
        self.assertEqual(len(comments), 1)
        self.assertEqual(made[0], (IDENTITY, "Task", 136, dict(identity=IDENTITY, criterion=2), "Provide asset 2"))
        with patch.object(ra, "native_criteria", lambda: crit), self.assertRaisesRegex(Refused, "changed since the review"):
            body[0] = REQUIREMENT.replace("favicon", "icon")
            with patch("kit.runtime.pull_review.review_checkout"):
                ra.apply_review(*args, **kw)
