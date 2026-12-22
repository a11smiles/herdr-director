"""scope_intake start groups, candidate registration, queue decisions and the settled scan."""
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.scope_intake import (admit_sibling, carry_history, consider_row, register_candidates, settle_scan,
                                      start_group, _SKIP, _STOP)
from test_effects import MemoryStore, intake_context

SINCE = "2026-12-01T00:00:00+00:00"
FRESH = dict(createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0), body="")
WRITTEN = ["One result"]


def planned(*numbers, parent=9):
    return [dict(issue=n, parent=parent, status="Planned") for n in numbers]


class GroupFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(issue=10, since=SINCE))

    def ctx(self, rows, **options):
        options.setdefault("observe", lambda binding, row: (dict(FRESH), list(WRITTEN)))
        options.setdefault("ready", lambda *_: True)
        options.setdefault("clock", lambda: 1000)
        holding = dict(director=dict(settings=dict(holdExistingBacklog=True)))
        binding = options.pop("binding", dict(slug="r", root=self.root, project=holding))
        return intake_context(dict(machine="m", witness=self.root + "/head"), self.store, binding,
                              dict(iteration="week", issues=rows), [], 1, lambda: True, **options)


class AdmitSiblingTests(GroupFixture):
    def test_a_later_sibling_joins_only_when_claimed_new_unlinked_ready_and_stable(self):
        row, sibling = planned(41, 42)
        task = dict(FRESH)
        def admit(**options):
            claimed = options.pop("claimed", ())
            ctx = self.ctx([row, sibling], **options)
            ctx.claimed = list(claimed)
            return admit_sibling(ctx, row, task, WRITTEN, sibling)
        self.assertEqual(admit_sibling(self.ctx([row]), row, task, WRITTEN, row), (row, task, WRITTEN))
        self.assertEqual(admit(), (sibling, FRESH, WRITTEN))
        self.assertEqual(admit(coverage=lambda n: dict(ready=True))[0], sibling)
        self.assertIs(admit(claimed=[42]), _SKIP)
        self.assertIs(admit(ready=lambda *_: False), _SKIP)
        self.assertIs(admit(coverage=lambda n: dict(ready=False)), _SKIP)
        # a readiness check that could not run skips the sibling; a full project still ends the scan
        from kit.runtime.broker import CapacityFull
        from kit.runtime.dispatch import Refused
        def unmeasured(*_):
            raise Refused("readiness measurement unavailable for Task #42")
        def full(number):
            raise CapacityFull("project issue cap reached")
        self.assertIs(admit(ready=unmeasured), _SKIP)
        with self.assertRaises(CapacityFull):
            admit(coverage=full)
        self.assertIs(admit_sibling(self.ctx([row, dict(sibling, issue=10)]), row, task, WRITTEN, dict(sibling, issue=10)), _STOP)
        for name, changes in (("created before the cutover", dict(createdAt="2026-11-30T00:00:00Z")),
                              ("already has a pull request", dict(closedByPullRequestsReferences=dict(totalCount=1)))):
            with self.subTest(name):
                self.assertIs(admit(observe=lambda binding, item, c=changes: (dict(FRESH, **c), WRITTEN)), _STOP)
        reads = []
        def changing(binding, item):
            reads.append(1)
            return dict(FRESH), (WRITTEN if len(reads) == 1 else ["Different"])
        self.assertIs(admit(observe=changing), _STOP)


class StartGroupTests(GroupFixture):
    def test_the_group_skips_unready_siblings_and_adds_a_selected_task_that_no_sibling_scan_reached(self):
        rows = planned(40, parent=8) + planned(41, 42, 43)
        waiting = [dict(issue=42, next="await-requirement-review"), dict(issue=41, next="other")]
        ctx = self.ctx(rows, ready=lambda root, n: n != 42, capacity=lambda: (5, set()), origin="o", pending=waiting)
        group = start_group(ctx, rows[3], dict(FRESH), WRITTEN)
        self.assertEqual([selected["issue"] for selected, _, _ in group], [43])
        blocked = self.ctx(planned(41, 42), capacity=lambda: (5, set()), origin="o",
                           pending=[dict(issue=41, next="await-requirement-review")])
        blocked.cutoff = dict(issue=41, since=SINCE)
        alone = start_group(blocked, blocked.queue["issues"][1], dict(FRESH), WRITTEN)
        self.assertEqual([selected["issue"] for selected, _, _ in alone], [42])


class BusyJournalRegistrationTests(GroupFixture):
    def test_a_registration_that_loses_the_journal_is_made_again_in_place_while_it_holds_it(self):
        from kit.runtime.journal import Conflict
        from test_journal_hold import HeldStore
        busy = HeldStore(0)
        busy.state = self.store.state
        self.store = busy
        row = planned(41)[0]
        ctx = self.ctx([row])
        busy.rivals = 1
        registered = register_candidates(ctx, 41, [(row, dict(FRESH), WRITTEN)])
        self.assertEqual((registered["next"], registered["issue"], busy.holds), ("dispatch", 41, 1))
        self.assertIn("41", busy.state["tasks"])
        # a journal that moves under every turn still ends in the conflict the pass retries
        other = planned(42)[0]
        ctx = self.ctx([other])
        busy.rivals, busy.hold = 99, None
        with self.assertRaises(Conflict):
            register_candidates(ctx, 42, [(other, dict(FRESH), WRITTEN)])
        self.assertNotIn("42", busy.state["tasks"])


class RegisterCandidatesTests(GroupFixture):
    def register(self, candidates, after_cutoff=None, **options):
        ctx = self.ctx(planned(*[c[0]["issue"] for c in candidates]), **options)
        if after_cutoff:
            self.store.state.update(after_cutoff)
        return register_candidates(ctx, candidates[0][0]["issue"], candidates)

    def test_registration_refuses_a_lost_cutover_and_defers_to_a_fresh_selection_when_work_already_started(self):
        row = planned(41)[0]
        candidate = [(row, dict(FRESH), WRITTEN)]
        with self.assertRaisesRegex(Refused, "lost its cutover or project owner"):
            self.register(candidate, after_cutoff=dict(scopeIntake=dict(issue=99, since=SINCE)))
        self.store.state["scopeIntake"] = dict(issue=10, since=SINCE)
        self.store.state["tasks"] = {"7": dict(registrationOrigin="o")}
        self.assertEqual(self.register(candidate, origin="o"), dict(next="refresh-selection", issue=41))
        self.store.state["tasks"] = {"41": {}}
        self.assertEqual(self.register(candidate), dict(next="refresh-selection", issue=41))
        self.assertEqual(set(self.store.state["tasks"]), {"41"})

    def test_a_held_hot_file_skips_that_candidate_and_a_declared_scope_is_recorded_on_the_registered_one(self):
        scope = "## Scope\n- `hot.py`\n"
        held, free = planned(41, 42)
        binding = dict(slug="r", root=self.root, project=dict(hotFiles=["hot.py"]))
        self.store.state["tasks"] = {"9": dict(launchAdmission=dict(hotFiles=["hot.py"]))}
        self.store.state["actions"] = {"w": dict(issue=9, stage="development", status="sent")}
        self.assertIsNone(self.register([(held, dict(FRESH, body=scope), WRITTEN)], binding=binding))
        self.assertNotIn("41", self.store.state["tasks"])
        result = self.register([(held, dict(FRESH, body=scope), WRITTEN),
                                (free, dict(FRESH, body="## Scope\n- `other.py`\n"), WRITTEN)],
                               binding=binding, capacity=lambda: (3, set()), origin="o")
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 42))
        entry = self.store.state["tasks"]["42"]
        self.assertEqual((entry["declaredFiles"], entry["registrationOrigin"], entry["startGroup"]), (["other.py"], "o", "o"))
        self.assertNotIn("41", self.store.state["tasks"])


class ConsiderRowTests(GroupFixture):
    def test_a_queued_task_waits_on_readiness_or_review_and_refreshes_when_its_scope_moves(self):
        row = planned(41)[0]
        ctx = self.ctx([row], ready=lambda *_: False)
        self.assertIsNone(consider_row(ctx, row))
        self.assertEqual((ctx.pending, ctx.legacy), ([], []))
        review = dict(issue=41, ready=False, next="await-requirement-review")
        ctx = self.ctx([row], coverage=lambda n: review)
        self.assertIsNone(consider_row(ctx, row))
        self.assertEqual(ctx.pending, [review])
        reads = []
        def moving(binding, item):
            reads.append(1)
            return dict(FRESH, body="x" * len(reads)), WRITTEN
        ctx = self.ctx([row], observe=moving)
        self.assertEqual(consider_row(ctx, row), dict(next="refresh-selection", issue=41))
        # The default lane that readiness wrote is the process's own edit and keeps the selection.
        reads.clear()
        def defaulted(binding, item):
            reads.append(1)
            return dict(FRESH, body="criteria" if len(reads) == 1 else "criteria\n- Lane: Standard"), WRITTEN
        ctx = self.ctx([row], observe=defaulted)
        self.assertNotEqual((consider_row(ctx, row) or {}).get("next"), "refresh-selection")


class SettleScanTests(GroupFixture):
    def test_the_scan_reports_a_stale_receipt_refresh_then_legacy_history_then_pending_reviews_then_idle(self):
        row = planned(41)[0]
        self.store.state["migrationInventory"] = {"41": dict(pr=81, observedAt=0)}
        stale = self.ctx([row], inspect=Mock(return_value=dict(node="other", state="OPEN", pulls=[])), clock=lambda: 301,
                         observe=lambda binding, item: (dict(FRESH, id="I", state="OPEN"), WRITTEN))
        self.assertEqual(settle_scan(stale), dict(next="refresh-selection", issue=41))
        fresh = self.ctx([row], clock=lambda: 299)
        self.assertEqual(settle_scan(fresh), dict(next="no-eligible-task", iteration="week"))
        fresh.pending = [dict(issue=5)]
        self.assertEqual(settle_scan(fresh), dict(next="await-requirement-review", iteration="week", count=1,
                                                  items=[dict(issue=5)]))
        fresh.legacy = [7, 8]
        self.assertEqual(settle_scan(fresh), dict(next="reconcile-existing-task-history", iteration="week", count=2,
                                                  issues=[7, 8]))


class CarryHistoryTests(GroupFixture):
    def test_a_receipt_that_resumes_no_pr_and_has_no_plan_records_gains_no_history(self):
        receipt, state = dict(next="plan-only"), dict(self.store.state)
        carry_history(receipt, {}, dict(next="plan-only"), None, state, 7)
        self.assertEqual(receipt, dict(next="plan-only"))
