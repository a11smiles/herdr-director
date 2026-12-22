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


    def test_a_criterion_nobody_owns_is_a_coverage_gap_exempt_like_an_acceptance_gap_and_only_for_its_review(self):
        from kit.runtime.authority import canonical
        from kit.runtime.plans import save_bytes
        archive = Path(self.cfg["witness"]).with_suffix(".requirement-evidence")
        receipt = "b" * 64
        report = dict(newTasks=[dict(title="t", body="b", covers=[dict(criterion=4, role="implementation")])])
        self.db.state["acceptance"] = {}
        self.db.state.update(stages={"90/requirement-review": [receipt]},
                             actions={receipt: dict(id=receipt, issue=90, status="settled", disposition="approved",
                                                    assessment=save_bytes(archive, canonical(report)))})
        with self.assertRaisesRegex(Refused, "split Requirement"):
            self.submit()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.submit(acceptanceGap=dict(identity=receipt, criterion=4))["number"], 12)
        with self.assertRaisesRegex(Refused, "not the one its review recorded"):
            self.submit(acceptanceGap=dict(identity=receipt, criterion=5), title="other")
        with self.assertRaisesRegex(Refused, "not the one its review recorded"):
            self.submit(acceptanceGap=dict(identity="c" * 64, criterion=4), title="another")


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
            self.assertEqual(ra.advance(cfg, db, dict(slug="r"), lambda: True, None, memory=memory, read=read, clock=lambda: 100 + ra.EVERY - 1), 0)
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


GLORY_136 = """### Outcome

The G mark, the wordmark and the W&G monogram exist as production assets.

### Acceptance criteria

- [ ] G mark: yellow block G whose counter is the end of a barbell; used as the app icon (iOS, Android, favicon).
- [ ] Wordmark: white letters with a yellow ampersand, or yellow letters with a white ampersand; half-size ampersand with a knockout border over the S.
- [ ] W&G monogram kept for later use.
- [ ] SVG masters plus app icon sets for iOS and Android and favicons for web.

### Area

design-system

---
_Generated by [Claude Code](https://claude.ai/code)_
"""


class RealShapeTests(unittest.TestCase):
    """Glory #136's exact unnumbered criteria, and a numbered Requirement (#588's shape)."""
    def setUp(self):
        self.c = runpy.run_path(str(SCRIPTS / "criteria.py"))

    def test_unnumbered_criteria_are_read_by_place_and_ticked_without_rewording_a_line(self):
        found = self.c["requirement_parse"](GLORY_136)
        self.assertEqual([c["number"] for c in found], [1, 2, 3, 4])
        self.assertEqual(found[2]["text"], "W&G monogram kept for later use.")
        body, ticked = self.c["accept"](GLORY_136, report(["satisfied"] * 4))
        self.assertEqual(ticked, [1, 2, 3, 4])
        self.assertEqual(self.c["requirement_problems"](body), [])
        before = [l for l in GLORY_136.splitlines() if l.startswith("- [ ]")]
        after = [l for l in body.splitlines() if l.startswith("- [x]")]
        self.assertEqual([l[5:] for l in before], [l[5:] for l in after])
        self.assertIn("### Area\n\ndesign-system", body)

    def test_a_numbered_requirement_works_the_same_and_a_reworded_line_is_caught(self):
        numbered = "### Acceptance criteria\n\n- [ ] 1. Given x, when y, then z.\n\n### Area\n"
        body, _ = self.c["accept"](numbered, report(["satisfied"]))
        self.assertIn("- [x] 1. Given x, when y, then z.", body)
        self.assertEqual(self.c["requirement_problems"](body), [])
        self.assertIn("changed after it was ticked", self.c["requirement_problems"](body.replace("then z", "then w"))[0])

    def test_the_identity_and_the_acceptance_packet_use_the_real_shape(self):
        found = self.c["requirement_parse"](GLORY_136)
        self.assertEqual(ra.identity_of(found, [dict(number=350, mergedHead="x")]),
                         ra.identity_of(self.c["requirement_parse"](self.c["accept"](GLORY_136, report(["satisfied"] * 4))[0]),
                                        [dict(number=350, mergedHead="x")]))
        self.assertEqual(self.c["requirement_parse"]("no section"), [])


class TenTaskCountTests(unittest.TestCase):
    """requirement_size counts every direct Task, open or closed, and reads no state: the gap Task passes with ten present."""
    def read(self, args):
        if args[0] == "project":
            return {"id": "P"}
        nodes = [dict(id="t%d" % n, number=n, repository=dict(nameWithOwner="o/r"), issueType=dict(name="Task"),
                      projectItems=dict(totalCount=0, pageInfo=dict(hasNextPage=False, endCursor=None), nodes=[]))
                 for n in range(1, 11)]
        issue = dict(id="R", number=90, body="### Acceptance criteria\n- [ ] a", issueType=dict(name="Requirement"),
                     projectItems=dict(totalCount=0, pageInfo=dict(hasNextPage=False, endCursor=None), nodes=[]),
                     subIssues=dict(totalCount=10, pageInfo=dict(hasNextPage=False, endCursor=None), nodes=nodes))
        return dict(data=dict(repository=dict(nameWithOwner="o/r", issue=issue)))

    def test_ten_present_tasks_open_or_closed_are_ten_and_only_the_gap_may_add_an_eleventh(self):
        from kit.runtime.requirement_size import SUBS, requirement_size
        binding = dict(slug="o/r", project=dict(tracker=dict(number=1, owner="o", iterationField="Iteration")))
        self.assertNotIn("state", SUBS.replace("statusUpdated", ""))
        size = requirement_size(binding, 90, adding="new", read=self.read)
        self.assertEqual((len(size["tasks"]), size["proposedCount"], size["overLimit"]), (10, 11, True))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = MemoryStore()
        db.state["owner"] = dict(machine="m", terminal="t")
        db.state["project"] = "o/r"
        db.state["acceptance"] = {"90": dict(identity=IDENTITY, gaps=[1])}
        spec = dict(title="g", body="b", milestone="M", labels=["l"], blockers=[])
        remote = {}
        def go(**more):
            return create_task(dict(machine="m", witness=tmp.name + "/h"), db, binding, 90, dict(spec, **more), lambda: True,
                               measure=lambda b, p, *, adding: requirement_size(b, p, adding=adding, read=self.read),
                               prepare=Mock(return_value=(1, {})), send=lambda b, p, f, body: remote.update({body: 12}),
                               observe=lambda b, p, r: remote.get(marked("b", r["token"])))
        with self.assertRaisesRegex(Refused, "split Requirement"):
            go()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(go(acceptanceGap=dict(identity=IDENTITY, criterion=1))["number"], 12)


ACT = "1" * 64


class LostTurnTests(unittest.TestCase):
    def test_an_acceptance_turn_whose_analyst_went_silent_is_ended_and_sent_again_within_its_bound(self):
        from kit.runtime import monitor
        from kit.runtime.worker_receipts import action_area
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = dict(machine="m", project="r", worktree=tmp.name, checkoutRoot=tmp.name, witness=tmp.name + "/head")
        db = MemoryStore()
        cause = "accept/" + IDENTITY
        db.state.update(project="r", owner=dict(machine="m", terminal="d"), epoch=1)
        db.state["actions"][ACT] = dict(id=ACT, issue=136, stage=ra.STAGE, status="launched", epoch=1, ordinal=1, cause=cause,
                                         terminal="t9", sendClaimedAt=1000, reservedAt=990)
        db.state["acceptance"] = {"136": dict(identity=IDENTITY, status="reviewing", reviews=[ACT], marks=[], since=900)}
        area = action_area(cfg, ACT)
        (area / "grant").mkdir(parents=True)
        (area / "outbox").mkdir()
        idle = dict(state="live", address="t9", status=dict(state="done"), status_ms=2000_000)
        with patch("kit.runtime.worker_receipts.release_worker_grant", lambda *a, **k: None):
            self.assertTrue(monitor.end_silent_analyst(cfg, db, ACT, lambda: True, {}, read=lambda *a: idle,
                                                       clock=lambda: 2400, run=lambda *a, **k: None))
        self.assertEqual(db.state["actions"][ACT]["disposition"], "interrupted")
        sent = []
        def send(cfg_, store, binding, enabled, capacity, state, number, pack, cause_, brief, *, sender=None):
            sent.append(cause_)
            _, live = store.read()
            live["actions"][cause_] = dict(id=cause_, stage=ra.STAGE, cause=cause_, status="reserved", issue=number)
            store.append(store.tip, live)
        with patch.object(ra, "send", send), patch.object(ra, "observe", lambda *a, **k: dict(packet(), identity=IDENTITY)):
            self.assertEqual(ra.step(cfg, db, dict(slug="r"), lambda: True, None, 136, read=Mock(), clock=lambda: 2500), "turn")
        self.assertEqual(sent, [cause + "/again/1"])
        self.assertEqual(db.state["acceptance"]["136"]["status"], "reviewing")
