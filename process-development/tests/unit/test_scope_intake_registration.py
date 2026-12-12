"""Scope intake registers, reconciles or defers tracker-selected Tasks without double-spending history."""
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.broker import CapacityFull
from kit.runtime.dispatch import Refused
from kit.runtime.journal import Conflict
from kit.runtime.plans import save_bytes
from kit.runtime.scope_intake import (check_registration_target, delivery_lane, free_slots, intake_start,
                                      latest_issue, observe_scope, import_finished_merge, reconcile_scope)
from test_effects import MemoryStore, intake_context

CUTOFF = dict(issue=15, since="2026-12-01T00:00:00+00:00")


def task(created="2026-11-29T00:00:00Z", pulls=1, **changes):
    return dict(dict(id="I", state="OPEN", createdAt=created, body="", closedByPullRequestsReferences=dict(totalCount=pulls)),
                **changes)


def pull(**changes):
    delivery = dict(missingQa=[], qaWithoutExactHead=[], criterionProblems=[], unresolved=[], pendingChecks=[],
                    criteria=1, reviewedHead="h" * 40, mergeable="MERGEABLE", checkRollup="SUCCESS", draft=False)
    return dict(dict(state="OPEN", pr=81, head="a" * 40, createdAt="2026-11-30T00:00:00Z", delivery=delivery,
                     planGate=dict(approved=True, scope=True, conforms=True), planRecords=[]), **changes)


class IntakeFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.cfg = dict(witness=self.root + "/head", machine="m")
        self.store = MemoryStore()
        self.store.state.update(owner=dict(machine="m"), scopeIntake=dict(CUTOFF))
        self.binding = dict(slug="r", root=self.root)
        self.observed = {}
        self.inventories = {}

    def observe(self, binding, row):
        value = self.observed[row["issue"]]
        if isinstance(value, Exception):
            raise value
        return value

    def inspect(self, binding, issue):
        return copy.deepcopy(self.inventories[issue])

    def loses_owner(self):
        """Enabled at the cutover check, then gone when the receipt is journaled."""
        calls = []
        def enabled():
            calls.append(1)
            return len(calls) == 1
        return enabled

    def context(self, queue, claimed=(), enabled=lambda: True, **options):
        options.setdefault("observe", self.observe)
        options.setdefault("inspect", self.inspect)
        options.setdefault("ready", lambda *_: True)
        options.setdefault("clock", lambda: 1000)
        return intake_context(self.cfg, self.store, self.binding, queue, claimed, 1, enabled, **options)

    def select(self, queue, claimed=(), enabled=lambda: True, **options):
        """Reconcile the one queued existing Task the way the registration pass does."""
        ctx = self.context(queue, claimed, enabled, **options)
        row = queue["existing"][0]
        return reconcile_scope(ctx, row, *ctx.observe(self.binding, row))

class ExistingWorkReconciliationTests(IntakeFixture):
    def existing(self, **pull_changes):
        self.row = dict(issue=7, status="In Progress", parent=9)
        self.observed[7] = (task(), ["AC1"])
        self.inventories[7] = dict(next="resume-existing-pr", node="I", state="OPEN", pulls=[pull(**pull_changes)])
        return dict(iteration="week", existing=[self.row], issues=[])

    def test_verified_delivery_evidence_is_recorded_only_for_a_pr_older_than_the_cutover(self):
        result = self.select(self.existing())
        self.assertEqual((result["next"], result["verifyCompletion"], result["delivery"]["openThreads"]),
                         ("resume-existing-pr", True, 0))
        self.assertEqual((result["delivery"]["checks"], result["delivery"]["draft"], result["planGate"]["approved"]),
                         ("SUCCESS", False, True))
        self.assertEqual(result["criteriaDigest"], self.store.state["migrationInventory"]["7"]["criteriaDigest"])
        self.assertTrue((Path(self.root) / "head.scope-evidence" / result["evidence"]).is_file())
        self.setUp()
        late = self.existing(createdAt="2026-12-02T00:00:00Z")
        self.assertFalse(self.select(late)["verifyCompletion"])
        self.setUp()
        queue = self.existing()
        self.inventories[7]["pulls"][0]["planGate"] = None
        self.assertNotIn("planGate", self.select(queue))
        self.assertNotIn("verifyCompletion", self.store.state["migrationInventory"]["7"])
        self.setUp()
        queue = self.existing()
        self.inventories[7]["pulls"][0].pop("delivery")
        self.assertNotIn("delivery", self.select(queue))

    def test_a_changed_selection_pending_amendment_or_registered_task_defers_to_a_fresh_selection(self):
        queue = self.existing()
        self.inventories[7]["node"] = "other"
        self.assertEqual(self.select(queue), dict(next="refresh-selection", issue=7))
        self.inventories[7]["node"] = "I"
        self.inventories[7]["pulls"] = []
        self.assertEqual(self.select(queue)["next"], "refresh-selection")
        self.inventories[7]["pulls"] = [pull()]
        self.store.state["scopeReconciliations"] = {"r": dict(task=7, status="pending")}
        self.assertEqual(self.select(queue), dict(next="reconcile-task-scope", issue=7))
        self.store.state["scopeReconciliations"] = {}
        for key in ("tasks", "landedTasks"):
            self.store.state[key] = {"7": {}}
            with self.subTest(key):
                self.assertEqual(self.select(queue), dict(next="refresh-selection", issue=7))
            self.store.state[key] = {}
        with self.assertRaisesRegex(Refused, "lost its current project owner"):
            self.select(queue, enabled=self.loses_owner())
        def takeover(binding, issue):
            self.store.state["owner"] = dict(machine="other")
            return self.inspect(binding, issue)
        with self.assertRaisesRegex(Refused, "lost its current project owner"):
            self.select(queue, inspect=takeover)
        self.store.state["owner"] = dict(machine="m")

    def test_prior_spend_and_inconsistent_history_are_carried_into_the_new_receipt(self):
        queue = self.existing()
        old = dict(row=dict(self.row, status="Planned"), minimumSpent=dict(plan=7, conformance=0),
                   registration=dict(source="signed"))
        self.store.state["migrationInventory"] = {"7": old}
        self.inventories[7]["pulls"][0]["planRecords"] = [dict(minimumSpent=dict(plan=2, conformance=4))]
        result = self.select(queue)
        self.assertEqual((result["minimumSpent"], result["registration"]), (dict(plan=7, conformance=4),
                                                                              dict(source="signed")))
        self.setUp()
        queue = self.existing()
        self.observed[7] = (task(pulls=0), ["AC1"])
        recovery = dict(history="h1", reason="conflict")
        record = dict(minimumSpent=dict(plan=1, conformance=1), scopeRecovery=recovery, blob="b" * 40, path="p.json")
        self.inventories[7].update(next="plan-only", planRecords=[record], pulls=[])
        result = self.select(queue)
        self.assertEqual((result["next"], result["scopeRecovery"], result["minimumSpent"]),
                         ("resolve-inconsistent-plan-history", [dict(recovery, blob="b" * 40, path="p.json")],
                          dict(plan=1, conformance=1)))
        self.assertEqual(result["decisionOwner"], dict(machine="m"))
        self.setUp()
        queue = self.existing()
        self.observed[7] = (task(pulls=0), ["AC1"])
        self.store.state["planHistoryDecisions"] = {"h1": {}}
        self.inventories[7].update(next="plan-only", planRecords=[record], pulls=[])
        self.assertEqual(self.select(queue)["next"], "plan-only")
        self.setUp()
        queue = self.existing()
        self.store.state["repairQueue"] = dict(epoch=1, routes=[dict(issue=7, next="verify-existing-pr",
            trainRejection=dict(drop=dict(pr=81, head="a" * 40, reason="conflict")))])
        self.assertEqual(self.select(queue)["trainRejection"]["drop"]["reason"], "conflict")


class TerminalTransitionTests(IntakeFixture):
    def test_finished_tasks_import_only_a_verified_merge_and_skip_unverifiable_ones(self):
        self.store.state["migrationInventory"] = {"7": dict(pr=81, head="a" * 40)}
        queue = dict(iteration="week", finished=[7, 8], issues=[])
        landed = dict(next="verify-landed-task", pulls=[dict(state="OPEN", pr=1, head="x"), dict(state="MERGED",
                                                                                           pr=81, head="b" * 40)])
        def imports(claimed=(), enabled=lambda: True, **options):
            ctx = self.context(queue, claimed, enabled, **options)
            return import_finished_merge(ctx)
        self.inventories[7] = dict(landed, next="resume-existing-pr")
        self.assertIsNone(imports())
        self.inventories[7] = landed
        refused = Mock(side_effect=Refused("not mergeable"))
        self.assertIsNone(imports(import_merge=refused))
        refused.assert_called_once()
        self.assertIsNone(imports(claimed=[7], import_merge=refused))
        with self.assertRaisesRegex(Refused, "lost its current project owner"):
            imports(enabled=self.loses_owner())
        imported = imports(import_merge=lambda *args: dict(status="Done"))
        self.assertEqual((imported["next"], imported["pr"], imported["head"]), ("imported-merge", 81, "b" * 40))


class RegistrationInventoryTests(IntakeFixture):
    def test_the_cutover_issue_inventory_must_be_complete_and_owned_by_the_project(self):
        def read(slug="O/R", total=1, nodes=({"number": 4},), errors=None):
            return lambda args: dict(errors=errors, data=dict(repository=dict(
                nameWithOwner=slug, issues=dict(totalCount=total, nodes=list(nodes)))))
        self.assertEqual(latest_issue("o/r", read()), 4)
        self.assertEqual(latest_issue("o/r", read(total=0, nodes=())), 0)
        for label, reader in (("errors", read(errors=[1])), ("slug", read(slug="x/y")), ("count", read(total=3, nodes=())),
                              ("negative", read(nodes=({"number": -1},))), ("type", read(nodes=({"number": "4"},)))):
            with self.subTest(label), self.assertRaises(Refused):
                latest_issue("o/r", reader)

    def test_intake_cutoff_survives_lost_races_and_legacy_scope_evidence_is_not_opened(self):
        class Racing(MemoryStore):
            def __init__(self, losses):
                super().__init__()
                self.losses = losses
            def append(self, base, state):
                if self.losses:
                    self.losses -= 1
                    raise Conflict()
                return super().append(base, state)
        for losses, outcome in ((1, "ok"), (8, "conflict")):
            store = Racing(losses)
            store.state["owner"] = dict(machine="m")
            when = datetime(2026, 12, 1, tzinfo=timezone.utc)
            if outcome == "ok":
                self.assertEqual(intake_start(store, "m", 1, lambda: True, clock=lambda: when, latest=lambda _: 9,
                                              hold_existing=True),
                                 dict(issue=9, since=when.isoformat()))
            else:
                with self.assertRaisesRegex(Conflict, "ownership changed"):
                    intake_start(store, "m", 1, lambda: True, clock=lambda: when, latest=lambda _: 9, hold_existing=True)
        adopting = MemoryStore()
        adopting.state["owner"] = dict(machine="m")
        self.assertEqual(intake_start(adopting, "m", 1, lambda: True, latest=lambda _: 9),
                         dict(issue=0, since="1970-01-01T00:00:00+00:00", adoptedBacklog=9))
        store = MemoryStore()
        store.state["owner"] = dict(machine="other")
        with self.assertRaisesRegex(Refused, "current ownership"):
            intake_start(store, "m", 1, lambda: True)
        self.assertIsNone(delivery_lane(dict(witness=self.root + "/head"), dict(scope_evidence="e" * 64)))
        evidence = save_bytes(Path(self.root + "/head.scope-evidence"), json.dumps(
            dict(scope=dict(number=3, body="### Outcome\nx"))).encode())
        with patch("kit.runtime.scope_intake.runpy.run_path", return_value=dict(lane=lambda n, b: ("Trivial", n))):
            self.assertEqual(delivery_lane(dict(witness=self.root + "/head"), dict(scope_evidence=evidence)), "Trivial")

    def test_a_registered_task_must_be_open_match_its_criteria_and_agree_with_the_pr_inventory(self):
        links = dict(totalCount=0, nodes=[])
        row = dict(number=7, state="OPEN", body="### Acceptance criteria\n- [ ] 1. Verify output\n",
                   issueType=dict(name="Task"), closedByPullRequestsReferences=links)
        def check(observed, response=None, criteria=("Verify output",), inspect=None):
            reply = response if response is not None else dict(data=dict(repository=dict(nameWithOwner="O/R", issue=row)))
            patcher = patch("kit.runtime.scope_intake.inspect_existing_task", inspect or Mock())
            with patcher:
                check_registration_target(dict(slug="o/r"), 7, observed, list(criteria), read=lambda args: reply)
        check({})
        for response in (dict(errors=[1], data=dict(repository=dict(nameWithOwner="o/r", issue=row))), {},
                         dict(data=dict(repository=dict(nameWithOwner="x/y", issue=row)))):
            with self.subTest(response), self.assertRaisesRegex(Refused, "open Task in the registered project"):
                check({}, response)
        for changed in (dict(state="CLOSED"), dict(number=8), dict(issueType=dict(name="Requirement")), dict(issueType=None)):
            with self.subTest(changed), patch.dict(row, changed), self.assertRaisesRegex(Refused, "open Task"):
                check({})
        links.update(totalCount=1, nodes=[dict(number=4, state="OPEN", headRefOid="x")])
        with self.assertRaisesRegex(Refused, "reconcile the Task's current closing PR"):
            check({})
        links.update(totalCount=2)
        inventory = dict(next="resume-existing-pr", pulls=[dict(pr=4, state="OPEN", head="x")])
        check(dict(pr=4, head="x"), inspect=Mock(return_value=inventory))
        with self.assertRaisesRegex(Refused, "existing closing PR changed"):
            check(dict(pr=4, head="y"), inspect=Mock(return_value=inventory))
        with self.assertRaisesRegex(Refused, "existing closing PR changed"):
            check(dict(pr=4, head="x"), inspect=Mock(return_value=dict(inventory, next="verify-landed-task")))

    def test_scope_observation_refuses_a_changed_selection_before_reading_the_criteria(self):
        binding = dict(slug="o/r", project=dict(tracker=dict(statusField="Status")))
        row = dict(issue=4, parent=9, item="item", project="P", iteration="A", status="Planned")
        good = dict(id="I", number=4, state="OPEN", issueType=dict(name="Task"), repository=dict(nameWithOwner="o/r"),
                    parent=dict(number=9, repository=dict(nameWithOwner="o/r")),
                    body="### Acceptance criteria\n- [ ] 1. Verify output\n")
        item = dict(id="item", isArchived=False, project=dict(id="P"), status=dict(name="Planned"),
                    iteration=dict(iterationId="A"), content=good)
        for label, changes in (("archived", dict(isArchived=True)), ("project", dict(project=dict(id="Q"))),
                               ("status", dict(status=dict(name="Done"))), ("iteration", dict(iteration=None)),
                               ("item", dict(id="other"))):
            with self.subTest(label), self.assertRaisesRegex(Refused, "changed project, iteration or status"):
                observe_scope(binding, row, read=Mock(return_value=dict(data=dict(node=dict(item, **changes)))))
        with self.assertRaisesRegex(Refused, "changed project, iteration or status"):
            observe_scope(binding, row, read=Mock(return_value=dict(errors=[1], data=dict(node=item))))
        with self.assertRaisesRegex(Refused, "changed project, iteration or status"):
            observe_scope(binding, row, read=Mock(return_value=dict(data=dict(node=None))))
        for changes in (dict(state="CLOSED"), dict(issueType=dict(name="Requirement")), dict(number=5),
                        dict(repository=dict(nameWithOwner="x/y")), dict(parent=None)):
            with self.subTest(changes), self.assertRaisesRegex(Refused, "parent changed"):
                observe_scope(binding, row, read=Mock(return_value=dict(data=dict(
                    node=dict(item, content=dict(good, **changes))))))

    def test_free_slots_counts_the_remaining_project_issue_cap_and_refuses_when_full(self):
        state = dict(actions={}, tasks={}, stages={})
        with patch("kit.runtime.director.occupied_issues", return_value={1, 2}):
            self.assertEqual(free_slots(state, lambda: (3, {})), 1)
            with self.assertRaisesRegex(CapacityFull, "issue cap reached"):
                free_slots(state, lambda: (2, {}))
