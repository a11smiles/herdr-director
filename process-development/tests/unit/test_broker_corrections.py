import unittest
from unittest.mock import Mock, patch

from kit.runtime import broker as broker_module
from kit.runtime.broker import Broker, Refused
from test_effects import MemoryStore


def handle(broker, request):
    """Runs the broker handler for the request's operation, after the signature check that apply performs."""
    return getattr(broker, Broker.OPERATIONS[request["operation"]])(request)


class CorrectionCase(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.store.tip = 3
        self.state.update(project="r", owner=dict(machine="m", terminal="t"), tasks={})
        self.broker = Broker("r", self.store, Mock(), {"development": Mock()}, lambda: 100, machine="m", review_deadline=60)
        self.base = dict(schema=1, project="r", expires=500)

    @property
    def state(self):
        return self.store.state  # the store replaces its state on every append

    def request(self, operation, **fields):
        return dict(self.base, operation=operation, **fields)


class CorrectFindingTests(CorrectionCase):
    def admit(self, receipt="rev1", epoch=1):
        """Runs the correction's admission step against the current state without delivering to a worker."""
        captured = {}
        def deliver(store, issue, stage, cause, epoch_, send, admit=None, before_admit=None):
            captured["admit"] = admit
            return admit(self.state, issue, stage, cause, epoch_)
        with patch.object(broker_module, "deliver", deliver):
            return handle(self.broker, self.request("correct-finding", issue=1, epoch=epoch, receipt=receipt))

    def prepare(self):
        self.state["tasks"]["1"] = dict(stage="conformance", artifact="art", approvedPlan="plan1", criteria=["AC1"], active=None)
        self.state["actions"].update(
            art=dict(id="art", head="h1"),
            rev1=dict(id="rev1", stage="conformance", issue=1, disposition="revision-required", finding="f1", plan="plan1",
                      inputHead="h1"))
        self.state["stages"]["1/conformance"] = ["rev1"]
        self.broker.load_finding = Mock(return_value=dict(kind="criterion-gap", criterion="AC1", expected="e", observed="o"))

    def test_corrections_need_a_valid_request_current_ownership_and_a_prior_receipt_that_still_owns_the_stage(self):
        for name, fields in (("shape", dict(issue=1, epoch=1, receipt="r", extra=1)), ("receipt", dict(issue=1, epoch=1, receipt=5)),
                             ("issue", dict(issue="1", epoch=1, receipt="r")), ("project", dict(issue=1, epoch=1, receipt="r"))):
            with self.subTest(name), self.assertRaises(Refused):
                request = self.request("correct-finding", **fields)
                if name == "project":
                    request["project"] = "other"
                self.broker.load_finding = Mock()
                handle(self.broker, request)
        self.broker.load_finding = None
        with self.assertRaisesRegex(Refused, "invalid correction request"):
            self.admit()
        self.prepare()
        self.state["epoch"] = 2
        with self.assertRaises(Refused):
            self.admit()
        self.state["epoch"] = 1
        self.state["owner"] = dict(machine="other", terminal="t")
        with self.assertRaisesRegex(Refused, "different broker"):
            self.admit()
        self.state["owner"] = dict(machine="m", terminal="t")
        # a delivered correction is returned as is; an undelivered one is re-admitted only while it is still the open turn
        task = self.state["tasks"]["1"]
        task["correctionReceipts"] = {"rev1": "prior"}
        self.state["actions"]["prior"] = dict(id="prior", disposition="approved")
        self.assertEqual(self.admit()["id"], "prior")
        self.state["actions"]["prior"]["disposition"] = "not-delivered"
        self.state["stages"]["1/development"] = ["prior"]
        for name, edit in (("stage", lambda: task.update(stage="conformance")), ("active", lambda: task.update(stage="development", active="x")),
                           ("superseded", lambda: (task.update(active=None), self.state["stages"].update({"1/development": ["prior", "later"]})))):
            edit()
            with self.subTest(name):
                self.assertEqual(self.admit()["id"], "prior")
        task.update(stage="development", active=None)
        self.state["stages"]["1/development"] = ["prior"]
        self.broker.check_iteration = Mock()
        with patch.object(broker_module, "authorize_stage", return_value=dict(id="again")) as authorize:
            self.assertEqual(self.admit()["id"], "again")
        self.broker.check_iteration.assert_called_once_with(1)
        authorize.assert_called_once_with(self.state, 1, "development", 1)

    def test_a_new_correction_requires_the_current_authenticated_criterion_gap_for_the_current_head_and_plan(self):
        review = lambda: self.state["actions"]["rev1"]
        task = lambda: self.state["tasks"]["1"]
        for name, edit, message in (
                ("stage", lambda: review().update(stage="plan"), "requires the current authenticated finding"),
                ("disposition", lambda: review().update(disposition="approved"), "requires the current authenticated finding"),
                ("finding", lambda: review().pop("finding"), "requires the current authenticated finding"),
                ("not current", lambda: self.state["stages"].update({"1/conformance": ["rev1", "rev2"]}), "requires the current authenticated finding"),
                ("head", lambda: review().update(inputHead="h0"), "different head or plan"),
                ("plan", lambda: task().update(approvedPlan="plan2"), "different head or plan"),
                ("kind", lambda: setattr(self.broker, "load_finding", Mock(return_value=dict(kind="extra-step"))), "named criterion gap")):
            self.prepare()
            self.state["stages"]["1/conformance"] = ["rev1"]
            edit()
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                self.admit()
        self.prepare()
        self.broker.check_iteration = Mock()
        correction = dict(id="c1")
        with patch.object(broker_module, "authorize_correction", return_value=correction) as authorize, \
                patch.object(broker_module, "proof_assignment", return_value="proof-plan") as proof:
            self.broker.load_finding.return_value = dict(kind="criterion-gap", criterion="AC1", expected="e", observed="o", proof=True)
            action = self.admit()
        self.assertEqual((action["reviewReceipt"], action["inputHead"], action["plan"], action["proofAssignment"]),
                         ("rev1", "h1", "plan1", "proof-plan"))
        self.assertEqual(self.state["tasks"]["1"]["correctionReceipts"], {"rev1": "c1"})
        self.assertEqual(authorize.call_args.args[1:3], (1, authorize.call_args.args[2]))
        self.assertEqual(authorize.call_args.args[2].criterion, "AC1")
        proof.assert_called_once()
        # a measured remeasurement is corrected from its archived measurement rather than the review finding
        self.prepare()
        self.state["tasks"]["1"]["currentMeasurement"] = dict(digest="meas1", receipt="rev1", head="h1")
        self.broker.load_measurement = Mock(return_value=dict(kind="criterion-gap", criterion="AC1", expected="e2", observed="o2"))
        with patch.object(broker_module, "authorize_correction", return_value=dict(id="c2")):
            action = self.admit(receipt="meas1")
        self.assertEqual((action["measurement"], self.state["tasks"]["1"]["correctionReceipts"]["meas1"]), ("meas1", "c2"))
        self.assertNotIn("proofAssignment", action)


class PlanChangeAndClaimTests(CorrectionCase):
    def test_an_unchanged_resubmission_of_a_rejected_plan_stops_for_director_recovery(self):
        self.state["tasks"]["1"] = dict(stage="plan", active=None, candidatePlan="p2", criteria=["AC1"])
        self.state["actions"]["rej"] = dict(id="rej", disposition="revision-required", finding="f", plan="p1", stage="plan")
        self.state["stages"]["1/plan"] = ["rej"]
        self.broker.load_finding = Mock(return_value={"f": 1})
        self.broker.read_plan_text = Mock(side_effect=lambda digest: "text-" + digest)
        with patch("kit.runtime.reviews.finding_references", return_value=["ref"]), \
                patch("kit.runtime.reviews.revision_evidence", return_value=[dict(changed=False)]) as evidence, \
                patch("kit.runtime.reviews.assign_review", return_value={}) as assign:
            result = self.broker._check_plan_change(self.state, 1, "plan", "cause1", 1)
            self.assertIn("No substantive correction", result)
            self.assertEqual(self.state["tasks"]["1"]["reviewStop"], dict(stage="plan", receipt="rej", finding="f"))
            assign.assert_called_once()
            self.assertEqual(assign.call_args.kwargs, dict(observed_at=100))
            self.assertEqual(evidence.call_args.args[1:], ("text-p2", ["AC1"]))
            with self.assertRaisesRegex(Refused, "No substantive correction"):
                self.broker._check_plan_change(self.state, 1, "plan", "cause1", 1)
            # The adjudication admitted this very candidate: its review is no unchanged resubmission to refuse.
            self.state["tasks"]["1"]["reviewPermit"] = dict(receipt="rej", candidate="p2")
            self.assertIsNone(self.broker._check_plan_change(self.state, 1, "plan", "cause1", 1))
            self.state["tasks"]["1"]["reviewPermit"] = dict(receipt="rej", candidate="p3")
            with self.assertRaisesRegex(Refused, "No substantive correction"):
                self.broker._check_plan_change(self.state, 1, "plan", "cause1", 1)
            self.state["tasks"]["1"].pop("reviewPermit")
            evidence.return_value = [dict(changed=True)]
            self.state["tasks"]["1"].pop("reviewStop")
            self.assertIsNone(self.broker._check_plan_change(self.state, 1, "plan", "cause1", 1))
        for name, edit in (("active", lambda t: t.update(active="a")), ("stage", lambda t: t.update(stage="development")),
                           ("no candidate", lambda t: t.update(candidatePlan=None))):
            task = self.state["tasks"]["1"]
            saved = dict(task)
            edit(task)
            with self.subTest(name):
                self.assertIsNone(self.broker._check_plan_change(self.state, 1, "plan", "cause2", 1))
            task.clear()
            task.update(saved)
        self.state["actions"]["rej"]["disposition"] = "approved"
        self.assertIsNone(self.broker._check_plan_change(self.state, 1, "plan", "cause3", 1))
        self.state["owner"] = dict(machine="other", terminal="t")
        with self.assertRaisesRegex(Refused, "review requires the current Director"):
            self.broker._check_plan_change(self.state, 1, "plan", "cause3", 1)

    def test_plan_submission_and_claim_release_are_bound_to_the_active_broker_and_their_task_scope(self):
        plan = dict(issue=1, epoch=1, previous=None, text="draft")
        self.broker.archive_plan = Mock(return_value=("d1", ["a.py"]))
        for name, fields, message in (("issue", dict(plan, issue="1"), "invalid signed plan submission"),):
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                handle(self.broker, self.request("submit-plan", **fields))
        self.state["owner"] = dict(machine="other", terminal="t")
        with self.assertRaisesRegex(Refused, "requires the active project broker"):
            handle(self.broker, self.request("submit-plan", **plan))
        self.state["owner"] = dict(machine="m", terminal="t")
        for name, task, message in (("missing", None, "not awaiting a plan"),
                                    ("stage", dict(stage="development", active=None), "not awaiting a plan"),
                                    ("active", dict(stage="plan", active="a"), "not awaiting a plan"),
                                    ("assessed", dict(stage="plan", active=None, resourceAssessment="x", criteria=["AC1"]),
                                     "measured resources"),
                                    ("superseded", dict(stage="plan", active=None, candidatePlan="other", criteria=["AC1"]),
                                     "superseded")):
            self.state["tasks"] = {"1": task} if task else {}
            with self.subTest(name), patch.object(broker_module, "review_contract", return_value=None), \
                    patch.object(broker_module, "probe_contracts", return_value=[]), self.assertRaisesRegex(Refused, message):
                handle(self.broker, self.request("submit-plan", **plan))
        self.state["tasks"] = {"1": dict(stage="plan", active=None, criteria=["AC1"], candidatePlan="p0", scopeDecision="s1",
                                         scopeDecisions={"s1": dict(resources=dict(files=["other.py"]))})}
        with patch.object(broker_module, "review_contract", return_value=None), \
                patch.object(broker_module, "probe_contracts", return_value=[]), \
                self.assertRaisesRegex(Refused, "successor files differ"):
            handle(self.broker, self.request("submit-plan", **dict(plan, previous="p0")))
        self.state["tasks"]["1"]["scopeDecisions"]["s1"]["resources"]["files"] = ["a.py"]
        with patch.object(broker_module, "review_contract", return_value="contract"), \
                patch.object(broker_module, "probe_contracts", return_value=["probe"]):
            result = handle(self.broker, self.request("submit-plan", **dict(plan, previous="p0")))
        stored = self.store.state["tasks"]["1"]
        self.assertEqual((result["plan"], stored["candidatePlan"], stored["reviewContract"], stored["probeContracts"]),
                         ("d1", "d1", "contract", ["probe"]))
        tip = self.store.tip
        with patch.object(broker_module, "review_contract", return_value=None), patch.object(broker_module, "probe_contracts", return_value=[]):
            again = handle(self.broker, self.request("submit-plan", **dict(plan, previous="p0")))
        self.assertEqual((again["plan"], self.store.tip), ("d1", tip))
        # claim release refuses merges, foreign scopes and non-holders
        release = dict(issue=1, epoch=1, scope="s" * 4, evidence="a" * 64, files=["a.py"], reason="rescoped")
        for name, fields, message in (("merged", dict(release, reason="merged"), "require a verified train result"),
                                      ("evidence", dict(release, evidence="zz"), "invalid signed claim release")):
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                handle(self.broker, self.request("release-claims", **fields))
        self.state["owner"] = dict(machine="other", terminal="t")
        with self.assertRaisesRegex(Refused, "requires current broker ownership"):
            handle(self.broker, self.request("release-claims", **release))
        self.state["owner"] = dict(machine="m", terminal="t")
        self.state["tasks"]["1"]["scope_evidence"] = "different"
        with self.assertRaisesRegex(Refused, "must identify its holding task's scope"):
            handle(self.broker, self.request("release-claims", **release))
        self.state["tasks"]["1"].update(scope_evidence="s" * 4, launchAdmission=dict(writeFiles=["a.py"], hotFiles=["a.py", "b.py"]))
        with patch.object(broker_module, "release_claims", return_value=True) as released:
            result = handle(self.broker, self.request("release-claims", **release))
        self.assertEqual((result["issue"], released.call_args.args[1:]), (1, (["a.py"], "rescoped", "a" * 64)))


if __name__ == "__main__":
    unittest.main()
