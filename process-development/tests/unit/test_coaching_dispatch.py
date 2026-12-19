import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import copy
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import coaching
from kit.runtime.authority import canonical
from kit.runtime.coaching import (admit_coach, launch_coaching_qa, launch_window, prepare_window, verify_coaching_qa,
                                  verify_events, verify_report)
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import read_plan, save_bytes
from test_effects import MemoryStore

SLOT = "r/coaching/2026-12-04T14:43:00+00:00"
END = 1796395380
COUNTS = dict(entries=1, toolCalls=0, messages=0, queued=0, answers=0, denials=0, failedTools=0)
SOURCE = "a" * 64


def inventory(rows, unread=0, sessions=True):
    session = dict(source=SOURCE, nested=False, unread=0, rows=rows)
    return dict(harness="codex", unread=unread, sessions=[session] if sessions else [])


class WindowFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = dict(project="r", machine="m", witness=str(Path(self.tmp.name) / "head"))
        self.archive = Path(self.cfg["witness"]).with_suffix(".coaching-evidence")
        self.store = MemoryStore()
        self.store.state["owner"] = dict(machine="m", terminal="t")

    def snapshot(self, data):
        return save_bytes(self.archive, canonical(data))

    def action(self, **fields):
        base = dict(stage="plan", issue=1, terminal="t", reservedAt=END - 3000, settledAt=END - 1000,
                    acknowledgedAt=END - 2900, disposition="approved")
        return dict(base, **fields)


class PrepareWindowTests(WindowFixture):
    def test_refuses_foreign_slots_owners_and_overlapping_windows(self):
        with self.assertRaisesRegex(Refused, "different project"):
            prepare_window(self.cfg, self.store, 1, "other/coaching/2026-12-04T14:43:00+00:00")
        with self.assertRaisesRegex(Refused, "UTC"):
            prepare_window(self.cfg, self.store, 1, "r/coaching/2026-12-04T14:43:00+02:00")
        with self.assertRaisesRegex(Refused, "epoch"):
            prepare_window(self.cfg, self.store, 2, SLOT)
        with self.assertRaisesRegex(Refused, "registered project owner"):
            prepare_window(dict(self.cfg, machine="elsewhere"), self.store, 1, SLOT)
        self.store.state["jobs"] = {"r/coaching/x": dict(job="coaching", state="reserved", end=END - 10)}
        with self.assertRaisesRegex(Refused, "still owns"):
            prepare_window(self.cfg, self.store, 1, SLOT)
        self.store.state["jobs"]["r/coaching/x"].update(state="complete", end=END + 5, receipt="p")
        with self.assertRaisesRegex(Refused, "precedes"):
            prepare_window(self.cfg, self.store, 1, SLOT)
        existing = dict(job="coaching", state="complete", end=END)
        self.store.state["jobs"][SLOT] = existing
        self.assertEqual(prepare_window(self.cfg, self.store, 1, SLOT), existing)

    def test_every_source_is_accounted_for_with_the_span_that_cannot_be_verified(self):
        row = [[END - 2000, COUNTS]]
        ack = self.snapshot(inventory(row))
        rewritten = self.snapshot(inventory([[END - 2000, dict(COUNTS, entries=2)]]))
        unread = self.snapshot(inventory(row, unread=1))
        actions = {
            "a1-no-logs": self.action(),
            "a2-ack-only": self.action(coachingSnapshots=dict(ack=ack), coachingRole="developer"),
            "a3-lower-bound": self.action(coachingSnapshots=dict(ack=rewritten, settle=ack)),
            "a4-unread": self.action(coachingSnapshots=dict(ack=unread)),
            "a5-clean": self.action(coachingSnapshots=dict(ack=ack, settle=ack), acknowledgedAt=END - 2900),
            "a6-later": self.action(reservedAt=END + 5),
            "a7-earlier": self.action(settledAt=END - 90000, reservedAt=END - 91000),
            "a8-open": dict(stage="plan", issue=2, terminal="t"),
        }
        self.store.state["actions"] = actions
        cfg = dict(self.cfg, instructionSources=dict(rules=dict(coaching=dict(value=dict(maxInstructionEdits=2)))))
        record = prepare_window(cfg, self.store, 1, SLOT)
        packet = json.loads(read_plan(self.archive, record["evidence"]))
        by_receipt = {row["receipt"]: row for row in packet["actions"]}
        self.assertEqual(sorted(by_receipt), ["a1-no-logs", "a2-ack-only", "a3-lower-bound", "a4-unread", "a5-clean",
                                              "a8-open"])
        self.assertEqual(by_receipt["a1-no-logs"]["unverifiedSpan"]["reason"], "missing-or-unread-log")
        self.assertEqual(by_receipt["a2-ack-only"]["role"], "developer")
        self.assertEqual(by_receipt["a2-ack-only"]["unverifiedSpan"], dict(start=END - 2900, end=END - 1000,
                                                                          reason="after-acknowledgment"))
        self.assertEqual(by_receipt["a3-lower-bound"]["unverifiedSpan"]["reason"], "log-changed-between-snapshots")
        self.assertTrue(by_receipt["a3-lower-bound"]["logs"]["countsAreLowerBounds"])
        self.assertEqual(by_receipt["a4-unread"]["unverifiedSpan"]["reason"], "missing-or-unread-log")
        self.assertNotIn("unverifiedSpan", by_receipt["a5-clean"])
        self.assertEqual(by_receipt["a8-open"]["unverifiedSpan"]["end"], END)
        self.assertEqual((packet["start"], packet["end"], packet["previousReport"]), (END - 86400, END, None))
        self.assertEqual(packet["delivery"], dict(maxInstructionEdits=2))
        self.assertTrue(record["deliveryRequired"])
        self.assertEqual(self.store.state["jobs"][SLOT], record)

    def test_a_concurrent_journal_write_retries_and_a_permanent_one_gives_up(self):
        class Racing(MemoryStore):
            def __init__(self, losses):
                super().__init__()
                self.losses = losses
                self.reads = 0

            def read(self):
                self.reads += 1
                return super().read()

            def append(self, base, state):
                if self.losses:
                    self.losses -= 1
                    raise Conflict()
                return super().append(base, state)
        racing = Racing(1)
        racing.state["owner"] = dict(machine="m", terminal="t")
        record = prepare_window(self.cfg, racing, 1, SLOT)
        self.assertEqual((racing.reads, record["state"], "deliveryRequired" in record), (2, "reserved", False))
        stuck = Racing(99)
        stuck.state["owner"] = dict(machine="m", terminal="t")
        with self.assertRaisesRegex(Conflict, "changed during evidence"):
            prepare_window(self.cfg, stuck, 1, SLOT)
        self.assertEqual(stuck.reads, 8)


class VerifyEventsTests(unittest.TestCase):
    def test_only_bounded_metric_inventories_are_accepted(self):
        good = inventory([[5, COUNTS], [9, COUNTS]])
        self.assertEqual(verify_events(json.dumps(good), "codex"), good)
        bad_session = lambda **k: dict(good, sessions=[dict(good["sessions"][0], **k)])
        cases = {
            "harness": (dict(good, harness="claude"), "source inventory"),
            "extra key": (dict(good, extra=1), "source inventory"),
            "unread": (dict(good, unread=-1), "source inventory"),
            "source": (bad_session(source="zz"), "session inventory"),
            "nested": (bad_session(nested=1), "session inventory"),
            "duplicate": (dict(good, sessions=good["sessions"] * 2), "session inventory"),
            "order": (bad_session(rows=[[9, COUNTS], [5, COUNTS]]), "counters"),
            "empty entry": (bad_session(rows=[[5, dict(COUNTS, entries=0)]]), "counters"),
            "fields": (bad_session(rows=[[5, dict(entries=1)]]), "counters"),
            "huge": (bad_session(rows=[[5, dict(COUNTS, entries=2 ** 53)]]), "counters"),
        }
        for name, (data, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                verify_events(json.dumps(data), "codex")
        with self.assertRaisesRegex(Refused, "source inventory"):
            verify_events(json.dumps([]), "codex")
        with self.assertRaisesRegex(Refused, "source inventory"):
            verify_events(json.dumps(good), "other")


class AdmitCoachTests(WindowFixture):
    def pending(self, **job):
        state = copy.deepcopy(self.store.state)
        state.setdefault("jobs", {})[SLOT] = dict(dict(job="coaching", state="reserved", evidence="e" * 64), **job)
        return state

    def test_admission_is_idempotent_and_bounded_by_the_five_turn_limit(self):
        state = self.pending()
        for args, message in (((None, "coaching", SLOT, 2), "epoch"), ((1, "coaching", SLOT, 1), "pending project"),
                              ((None, "plan", SLOT, 1), "pending project"), ((None, "coaching", "x", 1), "pending project")):
            with self.subTest(args), self.assertRaisesRegex(Refused, message):
                admit_coach(copy.deepcopy(state), *args, slot=SLOT, evidence="e" * 64, head="h", capacity=None)
        with self.assertRaisesRegex(Refused, "pending project"):
            admit_coach(copy.deepcopy(state), None, "coaching", SLOT, 1, slot=SLOT, evidence="wrong", head="h",
                        capacity=None)
        row = admit_coach(state, None, "coaching", SLOT, 1, slot=SLOT, evidence="e" * 64, head="h", capacity=None)
        self.assertEqual((row["ordinal"], row["status"], row["inputHead"]), (1, "reserved", "h"))
        self.assertEqual(state["jobs"][SLOT]["action"], row["id"])
        self.assertIs(admit_coach(state, None, "coaching", SLOT, 1, slot=SLOT, evidence="e" * 64, head="h",
                                  capacity=None), state["actions"][row["id"]])
        full = self.pending()
        full["stages"][SLOT] = list("12345")
        with self.assertRaisesRegex(Refused, "five-turn"):
            admit_coach(full, None, "coaching", SLOT, 1, slot=SLOT, evidence="e" * 64, head="h", capacity=None)
        with self.assertRaises(Exception) as caught:
            admit_coach(self.pending(), None, "coaching", SLOT, 1, slot=SLOT, evidence="e" * 64, head="h",
                        capacity=lambda: (0, set()))
        self.assertIn("cap", str(caught.exception))

    def test_a_correction_needs_the_reviewed_base_and_carries_the_independent_findings(self):
        state = self.pending()
        writer = admit_coach(state, None, "coaching", SLOT, 1, slot=SLOT, evidence="e" * 64, head="h", capacity=None)
        job = state["jobs"][SLOT]
        job.update(state="correction-required", qaAssessment="qa", securityRechecks=1, publishedFiles=["a.md"],
                   correctedTree="tree", qaAction="x")
        for mutate, message in ((lambda: None, "reviewed base"), (lambda: writer.update(inputHead="h", status="settled"),
                                                                     None)):
            mutate()
            if message:
                with self.assertRaisesRegex(Refused, message):
                    admit_coach(copy.deepcopy(state), None, "coaching", SLOT, 1, slot=SLOT, evidence="e" * 64,
                                head="h", capacity=None)
        job["qaAssessment"] = None
        with self.assertRaisesRegex(Refused, "independent findings"):
            admit_coach(copy.deepcopy(state), None, "coaching", SLOT, 1, slot=SLOT, evidence="e" * 64, head="h",
                        capacity=None)
        job["qaAssessment"] = "qa"
        with self.assertRaisesRegex(Refused, "reviewed base"):
            admit_coach(copy.deepcopy(state), None, "coaching", SLOT, 1, slot=SLOT, evidence="e" * 64, head="other",
                        capacity=None)
        second = admit_coach(state, None, "coaching", SLOT, 1, slot=SLOT, evidence="e" * 64, head="h", capacity=None)
        self.assertEqual((second["ordinal"], second["feedback"], second["previousWriter"]), (2, "qa", writer["id"]))
        self.assertEqual((second["previousFiles"], second["expectedTree"]), (["a.md"], "tree"))
        self.assertEqual((state["jobs"][SLOT]["state"], "qaAction" in state["jobs"][SLOT]), ("reserved", False))


class VerifyReportTests(unittest.TestCase):
    def setUp(self):
        self.packet = dict(slot=SLOT, actions=[dict(receipt="a1", logs={}), dict(receipt="a2")])
        self.action = dict(cause=SLOT, evidence="e", inputHead="h")
        self.report = dict(slot=SLOT, evidence="e", summary="Reviewed.",
                           sources=[dict(receipt="a1", coverage="worker-log-counts", observation="ok"),
                                    dict(receipt="a2", coverage="receipt-only", observation="none")],
                           findings=[dict(source="a1", role="developer", observation="late", correction="earlier")])

    def test_the_report_must_cover_exactly_the_packet_and_name_observable_corrections(self):
        self.assertIsNone(verify_report(self.packet, self.action, self.report, "approved"))
        mutations = {
            "outcome": lambda r: None,
            "slot": lambda r: r.update(slot="x"),
            "evidence": lambda r: r.update(evidence="y"),
            "keys": lambda r: r.pop("summary"),
            "blank summary": lambda r: r.update(summary="  "),
            "long summary": lambda r: r.update(summary="x" * 4001),
            "count": lambda r: r["sources"].pop(),
            "coverage": lambda r: r["sources"][1].update(coverage="worker-log-counts"),
            "receipt": lambda r: r["sources"][0].update(receipt="zz"),
            "row keys": lambda r: r["sources"][0].update(extra=1),
            "finding source": lambda r: r["findings"][0].update(source="zz"),
            "finding text": lambda r: r["findings"][0].update(correction=""),
            "finding shape": lambda r: r.update(findings=["x"]),
        }
        for name, mutate in mutations.items():
            report = copy.deepcopy(self.report)
            mutate(report)
            outcome = "rejected" if name == "outcome" else "approved"
            with self.subTest(name), self.assertRaises(Refused):
                verify_report(self.packet, self.action, report, outcome)

    def test_required_delivery_is_measured_against_the_assigned_head(self):
        packet = dict(self.packet, delivery=dict(maxInstructionEdits=1))
        report = dict(self.report, delivery=dict(patch="diff", files=["a.md"]))
        measured = dict(files=["a.md"], tree="t1")
        with patch("kit.runtime.coaching_changes.inspect_changes", return_value=measured) as inspect:
            self.assertEqual(verify_report(packet, self.action, report, "approved", repository="/repo"), measured)
            inspect.assert_called_once_with("/repo", "h", "diff", policy=dict(maxInstructionEdits=1))
            for action, delivery, repository, message in (
                    (self.action, report["delivery"], None, "proposed patch"),
                    (self.action, dict(patch="diff"), "/repo", "proposed patch"),
                    (self.action, dict(patch="diff", files=["b.md"]), "/repo", "file list"),
                    (dict(self.action, previousFiles=["c.md"]), report["delivery"], "/repo", "originally reviewed"),
                    (dict(self.action, expectedTree="t2"), report["delivery"], "/repo", "approved by QA")):
                with self.subTest(message), self.assertRaisesRegex(Refused, message):
                    verify_report(packet, action, dict(report, delivery=delivery), "approved", repository=repository)


class VerifyCoachingQaTests(unittest.TestCase):
    def setUp(self):
        self.packet = dict(slot=SLOT, assessment="w", base="h", files=["a.md"], coachingOnly=True, lane="Standard")
        self.action = dict(cause=SLOT, inputHead="h")
        self.report = dict(slot=SLOT, assessment="w", checks=["read it"], findings=[])

    def verify(self, report, outcome, packet=None, **kw):
        return verify_coaching_qa(packet or self.packet, self.action, report, outcome, **kw)

    def test_dispositions_follow_findings_lane_and_kind(self):
        self.assertEqual(self.verify(self.report, "approved"), dict(hasFindings=False))
        clerical = dict(self.report, findings=[dict(path="a.md", kind="wording", correction="fix")],
                        correctedPatch="diff")
        corrected = dict(files=["a.md"], coachingOnly=True, tree="t2")
        with patch("kit.runtime.coaching_changes.inspect_changes", return_value=corrected):
            self.assertEqual(self.verify(clerical, "approved", repository="/r"),
                             dict(hasFindings=True, correctedTree="t2"))
        substantive = dict(self.report, findings=[dict(path="a.md", kind="substantive", correction="fix")])
        self.assertEqual(self.verify(substantive, "revision-required"), dict(hasFindings=True))
        unpatched = {k: v for k, v in clerical.items() if k != "correctedPatch"}
        self.assertEqual(self.verify(unpatched, "revision-required", dict(self.packet, lane="High")),
                         dict(hasFindings=True))

    def test_inconsistent_reports_are_refused(self):
        clerical = dict(self.report, findings=[dict(path="a.md", kind="wording", correction="fix")])
        cases = [
            ("not dict", [], "approved", None, "observations"),
            ("slot", dict(self.report, slot="x"), "approved", None, "observations"),
            ("no checks", dict(self.report, checks=[]), "approved", None, "observations"),
            ("blank check", dict(self.report, checks=[" "]), "approved", None, "observations"),
            ("findings type", dict(self.report, findings="x"), "approved", None, "observations"),
            ("path", dict(self.report, findings=[dict(path="b.md", kind="wording", correction="x")]), "approved", None,
             "changed path"),
            ("kind", dict(self.report, findings=[dict(path="a.md", kind="odd", correction="x")]), "approved", None,
             "changed path"),
            ("disposition", clerical, "revision-required", None, "disposition"),
            ("approved substantive", dict(self.report, findings=[dict(path="a.md", kind="substantive", correction="x")]),
             "approved", None, "disposition"),
            ("no patch", clerical, "approved", "/r", "exact corrected patch"),
            ("no repository", dict(clerical, correctedPatch="d"), "approved", None, "exact corrected patch"),
            ("stray patch", dict(self.report, correctedPatch="d"), "approved", None, "only clerical"),
        ]
        for name, report, outcome, repository, message in cases:
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                self.verify(report, outcome, repository=repository)
        wrong = dict(files=["b.md"], coachingOnly=True, tree="t")
        with patch("kit.runtime.coaching_changes.inspect_changes", return_value=wrong), \
                self.assertRaisesRegex(Refused, "amend the assigned"):
            self.verify(dict(clerical, correctedPatch="d"), "approved", repository="/r")


class FakeDirector:
    def __init__(self, store, cfg, enabled=True):
        self.store, self.cfg, self.on = store, cfg, enabled
        self.broker = SimpleNamespace(capacity=None)

    def enabled(self):
        return self.on


class LaunchTests(WindowFixture):
    def setUp(self):
        super().setUp()
        self.cfg.update(targets=dict(coaching=dict(harness="codex", role="coach", model="m1"),
                                     qa=dict(harness="claude", role="qa")), worktree="/wt", checkoutRoot="/co")
        self.director = FakeDirector(self.store, self.cfg)

    def patches(self):
        @contextmanager
        def checkout(_binding):
            yield dict(root="/trusted")
        sent = []

        def send(cfg, store, enabled, source, head, spec, command, files, action, *, writable):
            sent.append(dict(head=head, spec=spec, command=command, files=files, action=action, writable=writable))
            return "terminal-1"
        stack = [patch("kit.runtime.config.project_binding", return_value=dict(slug="r")),
                 patch("kit.runtime.pull_review.review_checkout", checkout),
                 patch("kit.runtime.train_source.git", return_value="b" * 40),
                 patch("kit.runtime.reviewer_launch.send_reviewer", send)]
        return stack, sent

    def run_with(self, call):
        stack, sent = self.patches()
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        return call(), sent

    def reserve_window(self, delivery=False):
        cfg = dict(self.cfg)
        if delivery:
            cfg["instructionSources"] = dict(rules=dict(coaching=dict(value=dict(maxInstructionEdits=1))))
        return prepare_window(cfg, self.store, 1, SLOT)

    def test_coach_launch_delivers_the_signed_window_once(self):
        job = self.reserve_window(delivery=True)
        packet = json.loads(read_plan(self.archive, job["evidence"]))
        idle, sent = self.run_with(lambda: launch_window(FakeDirector(self.store, self.cfg, enabled=False), SLOT, job,
                                                         lambda: True))
        self.assertEqual((idle, sent), (None, []))
        action, sent = self.run_with(lambda: launch_window(self.director, SLOT, job, lambda: True))
        self.assertEqual((action["terminal"], action["stage"], len(sent)), ("terminal-1", "coaching", 1))
        self.assertEqual(sent[0]["head"], "b" * 40)
        self.assertFalse(sent[0]["writable"])
        self.assertEqual(sorted(sent[0]["files"]), ["assignment-evidence.json", "packet.json"])
        self.assertIn("project requires a coaching change", sent[0]["command"][-1] if isinstance(sent[0]["command"], list)
                      else str(sent[0]["command"]))
        self.assertEqual(self.store.state["actions"][action["id"]]["target"],
                         dict(role="coach", harness="codex", model="m1"))
        again, sent = self.run_with(lambda: launch_window(self.director, SLOT, self.store.state["jobs"][SLOT],
                                                          lambda: True))
        self.assertEqual(sent, [])
        # a window whose packet was captured for another project, or whose timers stopped, never dispatches
        foreign = save_bytes(self.archive, canonical(dict(packet, project="other")))
        with self.assertRaisesRegex(Refused, "another project window"):
            self.run_with(lambda: launch_window(self.director, SLOT, dict(job, evidence=foreign), lambda: True))
        self.assertIsNone(launch_window(self.director, SLOT, job, lambda: False))

    def test_correction_launch_resends_the_proposal_and_findings_at_the_reviewed_base(self):
        job = self.reserve_window(delivery=True)
        writer = admit_coach(self.store.state, None, "coaching", SLOT, 1, slot=SLOT, evidence=job["evidence"], head="c" * 40,
                             capacity=None)
        writer["status"] = "settled"
        proposal = save_bytes(self.archive, b'{"patch": "p"}')
        findings = save_bytes(self.archive, b'{"findings": []}')
        stored = self.store.state["jobs"][SLOT]
        stored.update(state="correction-required", assessment=proposal, qaAssessment=findings, action=writer["id"])
        self.store.tip += 1
        action, sent = self.run_with(lambda: launch_window(self.director, SLOT, dict(stored), lambda: True))
        self.assertEqual(sent[0]["head"], "c" * 40)
        self.assertEqual(sorted(sent[0]["files"]), ["assignment-evidence.json", "packet.json", "previous-proposal.json",
                                                    "qa-findings.json"])
        self.assertEqual(sent[0]["files"]["qa-findings.json"], b'{"findings": []}')
        changed = dict(stored, qaAssessment=save_bytes(self.archive, b'{"findings": ["new"]}'))
        with self.assertRaisesRegex(Refused, "feedback changed"):
            self.run_with(lambda: launch_window(self.director, SLOT, changed, lambda: True))

    def test_qa_launch_reviews_the_exact_writer_patch_once_within_its_budget(self):
        job = self.reserve_window(delivery=True)
        writer = admit_coach(self.store.state, None, "coaching", SLOT, 1, slot=SLOT, evidence=job["evidence"], head="c" * 40,
                             capacity=None)
        writer["status"] = "settled"
        report = save_bytes(self.archive, canonical(dict(summary="s", delivery=dict(patch="diff", files=["a.md"]))))
        stored = self.store.state["jobs"][SLOT]
        stored.update(state="awaiting-qa", assessment=report, action=writer["id"], coachingOnly=True, reviewedTree="t")
        self.store.tip += 1
        live = dict(stored)
        idle, _ = self.run_with(lambda: launch_coaching_qa(FakeDirector(self.store, self.cfg, enabled=False), SLOT, live,
                                                           lambda: True))
        self.assertIsNone(idle)
        action, sent = self.run_with(lambda: launch_coaching_qa(self.director, SLOT, live, lambda: True))
        self.assertEqual((action["terminal"], sent[0]["head"], sent[0]["files"]["changes.patch"]), ("terminal-1", "c" * 40,
                                                                                                   b"diff"))
        packet = json.loads(sent[0]["files"]["packet.json"])
        self.assertEqual((packet["files"], packet["lane"], packet["tree"]), (["a.md"], "High", "t"))
        self.assertEqual(self.store.state["jobs"][SLOT]["qaAction"], action["id"])
        stale = dict(live, assessment=save_bytes(self.archive, canonical(dict(summary="s", delivery=dict(patch="x",
                                                                                                        files=[])))))
        with self.assertRaisesRegex(Refused, "current signed writer assessment"):
            self.run_with(lambda: launch_coaching_qa(self.director, SLOT, dict(stale), lambda: True))


if __name__ == "__main__":
    unittest.main()
