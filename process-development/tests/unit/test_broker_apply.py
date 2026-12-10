import copy
import hashlib
import json
import unittest
from unittest.mock import Mock, patch

from kit.runtime import broker as broker_module
from kit.runtime.authority import canonical
from kit.runtime.broker import Broker, CapacityFull, Refused, admitted_stage, require_capacity, require_project_resources
from kit.runtime.dispatch import new_state
from kit.runtime.journal import Conflict
from kit.runtime.workflow import begin_task
from test_effects import MemoryStore

OWNER = dict(machine="m", terminal="t1")


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Case(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.tip = 4
        self.store.state.update(project="r", owner=dict(OWNER))
        self.trust = Mock()
        self.broker = Broker("r", self.store, self.trust, {"plan": Mock(return_value="t1")}, lambda: 100, machine="m")
        self.base = dict(schema=1, project="r", expires=500)

    def apply(self, operation, **fields):
        return self.broker.apply(dict(self.base, operation=operation, **fields), "sig")


class SignedOperationTests(Case):
    def test_resume_permits_remeasurement_and_ownership_refuse_malformed_foreign_or_stale_requests(self):
        with patch("kit.runtime.native_review_permits.issue_permit", return_value="permit") as permit:
            self.assertEqual(self.apply("issue-review-permit", epoch=1, subject="s", source="x", reason="y"), "permit")
            self.assertEqual(permit.call_args.args[1:3], ("m", "r"))
        self.trust.verify.assert_called_with(dict(self.base, operation="issue-review-permit", epoch=1, subject="s",
                                                  source="x", reason="y"), "sig", "process-owner")
        remeasure = dict(issue=1, epoch=1, receipt="r", head="h", criterion="c", check="k", observed="o")
        with self.assertRaisesRegex(Refused, "invalid signed remeasurement"):
            self.apply("remeasure-finding", **remeasure)
        self.broker.archive_measurement = Mock()
        self.broker.load_finding = Mock()
        for name, edit in (("expired", dict(expires=100)), ("issue", dict(issue="1")), ("project", dict(project="x")),
                           ("schema", dict(schema=True))):
            with self.subTest(name), self.assertRaises(Refused):
                self.broker.apply(dict(self.base, operation="remeasure-finding", **dict(remeasure, **edit)), "sig")
        with patch.object(broker_module, "register_remeasurement", return_value="measured") as register:
            self.assertEqual(self.apply("remeasure-finding", **remeasure), "measured")
            self.assertEqual(register.call_args.args[:2], (self.store, "m"))
        with patch.object(broker_module, "address", side_effect=lambda terminal: terminal):
            resume = dict(epoch=1, machine="m", terminal="t1")
            result = self.broker.apply(dict(schema=1, project="r", operation="resume", **resume), "sig")
            self.assertEqual((result["revision"], result["brief"]["epoch"]), (4, 1))
            for name, edit, message in (("machine", dict(machine="x"), "invalid Director recovery"),
                                        ("project", dict(project="x"), "invalid Director recovery"),
                                        ("terminal", dict(terminal="t9"), "requires current ownership"),
                                        ("epoch", dict(epoch=9), "")):
                with self.subTest(name), self.assertRaisesRegex(Refused, message):
                    self.broker.apply({**dict(schema=1, project="r", operation="resume"), **resume, **edit}, "sig")
            self.store.state["project"] = "other"
            with self.assertRaisesRegex(Refused, "requires current ownership"):
                self.broker.apply(dict(schema=1, project="r", operation="resume", **resume), "sig")
            self.store.state["project"] = "r"
            # start/retire for another machine never reach the journal
            with self.assertRaisesRegex(Refused, "belongs to another machine"):
                self.apply("start", revision=4, machine="x", terminal="t1")
            start = dict(revision=4, machine="m", terminal="t2")
            for name, fields, message in (("expired", dict(start, expires=100), "invalid Director ownership"),
                                          ("extra", dict(start, expires=500, successor="s"), "invalid event shape"),
                                          ("stale", dict(start, expires=500, revision=3), "stale Director ownership")):
                with self.subTest(name), self.assertRaisesRegex(Refused, message):
                    self.apply("start", **fields)
            self.store.state["project"] = ""
            with self.assertRaisesRegex(Refused, "commission project"):
                self.apply("start", **dict(start, expires=500))
            self.store.state["project"] = "r"
            retire = dict(revision=4, machine="m", terminal="t1", expires=500, successor="s")
            tip = self.store.tip
            result = self.apply("retire", **retire)
            self.assertEqual(self.store.tip, tip + 1)
            self.assertEqual((self.store.state["retirement"]["successor"], self.store.state["owner"]), ("s", None))

    def test_a_retirement_archives_the_handoff_and_the_successor_must_restore_it_before_claiming(self):
        package = dict(archive="a1")
        self.broker.archive_handoff = Mock(return_value=package)
        self.broker.restore_handoff = Mock()
        with patch.object(broker_module, "address", side_effect=lambda terminal: terminal):
            self.apply("retire", revision=4, machine="m", terminal="t1", expires=500, successor="n")
            self.assertEqual(self.store.state["retirement"]["evidenceArchive"], package)
            self.broker.archive_handoff.assert_called_once()
            tip = self.store.tip
            successor = Broker("r", self.store, self.trust, {}, lambda: 100, machine="n")
            with self.assertRaisesRegex(Refused, "must restore the signed project handoff"):
                successor.apply(dict(self.base, operation="start", revision=tip, machine="n", terminal="t2", expires=500), "sig")
            successor.restore_handoff = Mock()
            result = successor.apply(dict(self.base, operation="start", revision=tip, machine="n", terminal="t2", expires=500), "sig")
            successor.restore_handoff.assert_called_once_with(self.store.state, package)
            self.assertEqual(self.store.state["owner"]["machine"], "n")
            self.assertEqual(result["revision"], self.store.tip)
            # an unconfigured or different successor cannot claim over the retained archive
            self.store.state["retirement"] = dict(successor="someone", evidenceArchive=package)
            other = Broker("r", self.store, self.trust, {}, lambda: 100, machine="n")
            other.restore_handoff = Mock()
            self.store.state["owner"] = None
            with self.assertRaisesRegex(Refused, "must restore"):
                other.apply(dict(self.base, operation="start", revision=self.store.tip, machine="n", terminal="t3", expires=500), "sig")


class PlanHistoryRecoveryTests(Case):
    def request(self, **over):
        fields = dict(issue=7, epoch=1, history="h1", retain="d" * 64, text="plan text", reason="why", source="owner decision")
        fields.update(over)
        return fields

    def test_recovery_records_the_exact_approved_plan_once_and_refuses_everything_else(self):
        self.broker.check_registration = Mock()
        self.broker.archive_plan = Mock(return_value=("d" * 64, ["f.py"]))
        entry = dict(next="x", scopeRecovery=[dict(criteria=["c1"], history="h1", approved=dict(sha256="d" * 64))], pr=None)
        self.store.state["migrationInventory"] = {"7": entry}
        for name, edit in (("source", dict(source=" ")), ("reason", dict(reason="r" * 4001)), ("issue", dict(issue="7")),
                           ("expired", dict(expires=1))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "invalid signed plan history recovery"):
                self.broker.apply(dict(self.base, operation="resolve-plan-history", **self.request(**edit)), "sig")
        with self.assertRaisesRegex(Refused, "recovery must name the measured history"):
            self.apply("resolve-plan-history", **self.request(retain="e" * 64))
        with self.assertRaisesRegex(Refused, "recovery text differs from the actual approved plan"):
            self.broker.archive_plan.return_value = ("e" * 64, [])
            self.apply("resolve-plan-history", **self.request())
        self.broker.archive_plan.return_value = ("d" * 64, ["f.py"])
        self.broker.check_registration.reset_mock()
        row = self.apply("resolve-plan-history", **self.request())
        self.assertEqual(row, dict(history="h1", retain="d" * 64, reason="why", source="owner decision", issue=7, criteria=["c1"]))
        self.broker.check_registration.assert_called_once_with(7, self.store.state["migrationInventory"]["7"], ["c1"])
        self.assertEqual(self.store.state["migrationInventory"]["7"]["next"], "reconcile-existing-task-history")
        self.assertEqual(self.store.state["planHistoryDecisions"]["h1"], row)
        tip = self.store.tip
        self.assertEqual(self.apply("resolve-plan-history", **self.request()), row)
        self.assertEqual(self.store.tip, tip)
        with self.assertRaisesRegex(Refused, "already has a recorded recovery"):
            self.apply("resolve-plan-history", **self.request(reason="different"))
        self.store.state["planHistoryDecisions"] = {}
        self.store.state["migrationInventory"]["7"]["pr"] = 12
        self.apply("resolve-plan-history", **self.request())
        self.assertEqual(self.store.state["migrationInventory"]["7"]["next"], "resume-existing-pr")
        self.store.state["owner"] = dict(machine="other", terminal="t")
        with self.assertRaisesRegex(Refused, "requires the owning broker"):
            self.apply("resolve-plan-history", **self.request())
        self.store.state["owner"] = dict(OWNER)
        self.store.state["landedTasks"] = {"7": 1}
        self.store.state["planHistoryDecisions"] = {}
        with self.assertRaisesRegex(Refused, "recovery must name the measured history"):
            self.apply("resolve-plan-history", **self.request())


class RegisterTaskTests(Case):
    def request(self, **over):
        fields = dict(issue=9, epoch=1, criteria=["AC1"], evidence="a" * 64, history={"newTask": True})
        fields.update(over)
        return fields

    def test_registration_binds_scope_resources_and_source_once_and_replays_idempotently(self):
        source = dict(ref="refs/heads/main", revision="b" * 40)
        with patch.object(broker_module, "validate_source", side_effect=lambda value: value):
            first = self.apply("register-task", **self.request(resources=dict(files=["a.py"], sql=False, heavy=False), source=source))
            task = self.store.state["tasks"]["9"]
            self.assertEqual((first["scope_evidence"], task["scope_evidence"], task["source"]), ("a" * 64, "a" * 64, source))
            self.assertEqual(task["resources"]["files"], ["a.py"])
            tip = self.store.tip
            self.assertEqual(self.apply("register-task", **self.request(resources=dict(files=["a.py"], sql=False, heavy=False),
                                                                          source=source))["revision"], tip)
            for name, fields, message in (
                    ("evidence", self.request(evidence="b" * 64), "scope evidence changed"),
                    ("resources", self.request(resources=dict(files=["z.py"], sql=False, heavy=False), source=source),
                     "resource scope changed"),
                    ("source", self.request(resources=dict(files=["a.py"], sql=False, heavy=False),
                                            source=dict(source, revision="c" * 40)), "starting revision cannot be replaced"),
                    ("history", self.request(history={}), "initial stage budget cannot be replaced")):
                with self.subTest(name), self.assertRaisesRegex(Refused, message):
                    self.apply("register-task", **fields)
        for name, fields, message in (("shape", dict(self.request(), extra=1), "invalid event shape"),
                                      ("evidence", self.request(evidence="short"), "invalid signed task scope"),
                                      ("expired", dict(self.request(), expires=100), "invalid signed task scope")):
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                self.apply("register-task", **{k: v for k, v in fields.items() if k != "expires"}) if name != "expired" else \
                    self.broker.apply(dict(self.base, operation="register-task", **fields), "sig")
        # a task admitted before its scope was bound can no longer take a new resource or source claim
        self.store.state["tasks"]["8"] = dict(self.store.state["tasks"]["9"], active=None)
        late = self.request(issue=8, evidence="a" * 64, resources=dict(files=["q.py"], sql=False, heavy=False))
        self.store.state["tasks"]["8"].pop("resources", None)
        self.store.state["tasks"]["8"]["launchAdmission"] = {"claims": 1}
        with self.assertRaisesRegex(Refused, "task already admitted"):
            self.apply("register-task", **late)
        self.store.state["tasks"]["8"].pop("source", None)
        with patch.object(broker_module, "validate_source", side_effect=lambda value: value), \
                self.assertRaisesRegex(Refused, "starting revision already admitted"):
            self.apply("register-task", **dict(self.request(issue=8), source=source))

    def test_registration_of_adopted_work_requires_its_observed_history_pull_request_and_recovery(self):
        recorded = dict(next="resume-existing-pr", pr=5, head="h" * 40, evidence="a" * 64,
                        criteriaDigest=hashlib.sha256(canonical(["AC1"])).hexdigest(), minimumSpent={})
        self.store.state["migrationInventory"] = {"9": recorded}
        pull = dict(ref="refs/pull/5/head", revision="h" * 40)
        history = {"plan": dict(receipts=[], complete=True, stopped=False, lastRejected=False)}
        with patch.object(broker_module, "validate_source", side_effect=lambda value: value):
            for name, fields, message in (
                    ("new task", self.request(source=pull), "cannot acquire a new Task budget"),
                    ("head", self.request(history=history, source=dict(pull, revision="x" * 40)), "preserve the observed closing PR head"),
                    ("inventory", self.request(history=history, source=pull, evidence="b" * 64), "needs its observed scope")):
                with self.subTest(name), self.assertRaisesRegex(Refused, message):
                    self.apply("register-task", **fields)
            result = self.apply("register-task", **self.request(history=history, source=pull))
            self.assertEqual((result["next"], result["pr"], result["head"]), ("resume-existing-pr", 5, "h" * 40))
            self.assertEqual(recorded_row(self.store)["registration"]["scope"], "a" * 64)
            tip = self.store.tip
            self.apply("register-task", **self.request(history=history, source=pull))
            self.assertEqual(self.store.tip, tip)
            with self.assertRaisesRegex(Refused, "already has a frozen history"):
                self.apply("register-task", **self.request(history=dict(history, qa=dict(receipts=[], complete=False, stopped=False)), source=pull))
            fresh = self.request(issue=11, source=pull)
            with self.assertRaisesRegex(Refused, "reconcile the existing closing PR"):
                self.apply("register-task", **fresh)
        self.store.state["landedTasks"] = {"11": 1}
        with self.assertRaisesRegex(Refused, "task already landed"):
            self.apply("register-task", **self.request(issue=11))
        self.store.state["scopeReconciliations"] = {"s": dict(task=12, status="pending")}
        with self.assertRaisesRegex(Refused, "verify the pending Task scope amendment"):
            self.apply("register-task", **self.request(issue=12))
        self.store.state["migrationInventory"]["13"] = dict(scopeRecovery=[dict(history="hX", criteria=["AC1"])])
        with self.assertRaisesRegex(Refused, "requires a recorded recovery decision"):
            self.apply("register-task", **self.request(issue=13))
        self.store.state["planHistoryDecisions"] = {"hX": dict(criteria=["other"], retain="d" * 64, history="hX")}
        with self.assertRaisesRegex(Refused, "different written criteria"):
            self.apply("register-task", **self.request(issue=13, history={}))
        self.store.state["planHistoryDecisions"]["hX"]["criteria"] = ["AC1"]
        self.store.state["migrationInventory"]["13"]["minimumSpent"] = {"plan": 1}
        with self.assertRaisesRegex(Refused, "omits observed legacy reviews"):
            self.apply("register-task", **self.request(issue=13, history=history))
        self.store.state["migrationInventory"]["13"]["minimumSpent"] = {}
        self.apply("register-task", **self.request(issue=13, history={}))
        task = self.store.state["tasks"]["13"]
        self.assertEqual((task["stage"], task["approvedPlan"], task["adoptedPlan"]), ("development", "d" * 64, "hX"))


def recorded_row(store):
    return store.state["migrationInventory"]["9"]


class AdmissionTests(Case):
    def test_capacity_and_project_resource_gates_measure_once_and_refuse_a_full_project(self):
        state = dict(tasks={"1": {}, "2": {}}, actions={}, stages={}, requests={})
        measure = Mock(return_value=dict(policy="x"))
        capacity = Mock(return_value=(1, ["t"]))
        require_capacity(state, None)
        with patch.object(broker_module, "occupied_issues", return_value={2}):
            with self.assertRaises(CapacityFull):
                require_capacity(state, capacity, issue=1)
            require_capacity(state, capacity, issue=2)
        with patch.object(broker_module, "occupied_issues", return_value=set()):
            require_project_resources(state, 1, "plan", measure, capacity)
            self.assertEqual(state["tasks"]["1"]["launchAdmission"], dict(policy="x"))
            require_project_resources(state, 1, "plan", measure, capacity)
            measure.assert_called_once()
            state["tasks"]["2"].update(launchAdmission=dict(policy="launch-rules"), recheckClaims=False)
            require_project_resources(state, 2, "development", measure, capacity)
            self.assertEqual(measure.call_count, 2)
            self.assertNotIn("recheckClaims", state["tasks"]["2"])
            require_project_resources(state, 2, "plan", None, capacity)

    def test_stage_admission_refuses_duplicate_reviews_missing_plans_and_unrecovered_work(self):
        state = new_state("r")
        state["epoch"] = 1
        begin_task(state, 1, ["AC1"])
        task = state["tasks"]["1"]
        with self.assertRaisesRegex(Refused, "invalid request identity"):
            admitted_stage(state, 1, "plan", "", 1)
        task["active"] = "someone"
        with self.assertRaisesRegex(Refused, "different dispatch is already in flight"):
            admitted_stage(state, 1, "plan", "c1", 1)
        task["active"] = None
        with self.assertRaisesRegex(Refused, "requires a submitted plan"):
            admitted_stage(state, 1, "development", "c2", 1, require_plan=True)
        task["candidatePlan"] = "p1"
        state["actions"]["old"] = dict(plan="p1", disposition="approved")
        state["stages"]["1/plan"] = ["old"]
        with self.assertRaisesRegex(Refused, "plan already has a review receipt"):
            admitted_stage(state, 1, "plan", "c3", 1, require_plan=True)
        task.update(artifact="art", approvedPlan="p1")
        state["actions"]["art"] = dict(head="h1", proofAssignment=dict(x=1), assessment="proof1")
        state["actions"]["rev"] = dict(inputHead="h1", plan="p1", disposition="approved", proofEvidence="proof1")
        state["stages"]["1/qa"] = ["rev"]
        with self.assertRaisesRegex(Refused, "head and plan already have a review receipt"):
            admitted_stage(state, 1, "qa", "c4", 1, require_plan=True)
        state["actions"]["rev"]["proofEvidence"] = "older"
        with patch.object(broker_module, "authorize_stage", return_value=dict(id="qa-act")):
            action = admitted_stage(state, 1, "qa", "c5", 1, require_plan=True)
        self.assertEqual((action["proofEvidence"], action["inputHead"]), ("proof1", "h1"))
        self.assertEqual(state["requests"][hashlib.sha256(json.dumps([1, "qa", "c5"]).encode()).hexdigest()], "qa-act")
        # an interrupted developer needs its recorded evidence and plan, a measured plan, and the project's start gate
        task2 = dict(stage="recover-development", interruptedWorker="w1", approvedPlan="p1", candidatePlan="p1")
        state["tasks"]["2"] = task2
        state["actions"]["w1"] = dict(disposition="interrupted", plan="p1", interruptedEvidence="e1")
        with self.assertRaisesRegex(Refused, "needs its original source evidence"):
            admitted_stage(state, 2, "development", "c6", 1)
        state["workerRefills"] = {"w1": dict(finished=True)}
        check = Mock()
        with patch.object(broker_module, "authorize_stage", return_value=dict(id="act")):
            action = admitted_stage(state, 2, "development", "c7", 1, check_interrupted=check)
        self.assertEqual(action["interruptedWork"], dict(receipt="w1", digest="e1"))
        check.assert_called_once_with(state, 2, dict(receipt="w1", digest="e1"), "p1")
        state["tasks"]["3"] = dict(stage="development", approvedPlan="p9", resourceAssessment="p8", scope_evidence="s")
        with self.assertRaisesRegex(Refused, "lacks the architect's measured development resources"):
            admitted_stage(state, 3, "development", "c8", 1)
        state["tasks"]["3"].update(resourceAssessment="p9", launchAdmission=dict(requiresStart=True))
        with self.assertRaisesRegex(Refused, "task-start gate"):
            admitted_stage(state, 3, "development", "c9", 1)
        # review stops and agent assignment are carried onto the authorised action
        state["tasks"]["4"] = dict(stage="plan", candidatePlan="px", reviewStop=dict(stage="plan", references=["r1"]), reviewPermit="perm")
        state["stages"]["4/plan"] = ["rv"]
        state["actions"]["rv"] = dict(disposition="revision-required", finding="f")
        with patch.object(broker_module, "spend_review_permission") as spend, \
                patch.object(broker_module, "authorize_stage", return_value=dict(id="act2")):
            action = admitted_stage(state, 4, "plan", "c10", 1, targets=dict(plan=dict(harness="codex", model="m", extra=1)))
        spend.assert_called_once_with(state, 4, "plan")
        self.assertEqual((action["reviewAuthorization"], action["inheritedPlanReferences"], action["priorPlanReviews"]),
                         (dict(stop=state["tasks"]["4"]["reviewStop"], permit="perm"), ["r1"], ["rv"]))
        self.assertEqual((action["assignedAgent"], action["plan"]), (dict(harness="codex", model="m"), "px"))


if __name__ == "__main__":
    unittest.main()
