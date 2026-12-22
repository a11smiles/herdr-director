"""A referral carries its reason class, and a scope referral on an existing pull request becomes a scope decision."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.runtime import referral, review_repair, stop_rulings
from kit.runtime.dispatch import Refused

HEAD = "4e9ed416"
API = ["apps/api/src/services/push.ts", "packages/contracts/src/bodies.ts"]


def journal(disposition="referred-to-owner", **own):
    turn = dict(id="dev8", issue=451, stage="development", status="settled", disposition=disposition, repairPr=461,
                inputHead=HEAD, epoch=3, approvedRepairFiles=["apps/mobile"])
    hold = dict(dict(pr=461, head=HEAD, stage="development", governor="stop", defect=True, stopped="it referred", reason="held"), **own)
    entry = dict(pr=461, head=HEAD, ownerDecision=hold, governorRulings=[], row=dict(parent=9))
    return dict(project="o/r", epoch=3, owner=dict(machine="m"), actions=dict(dev8=turn), tasks={}, landedTasks={},
                stages={"451/development": ["dev8"]}, migrationInventory={"451": entry})


def said(**report):
    return lambda cfg, action: report or None


SCOPE = dict(requestedScope=[*API, "apps/mobile/src/push/register.ts"], finding="The server writes late.", reason="Needs a guard.")


class Store:
    def __init__(self, state):
        self.state = state

    def read(self):
        return 0, json.loads(json.dumps(self.state))

    def append(self, tip, state):
        self.state = state


class ClassTests(unittest.TestCase):
    def test_a_referral_is_read_in_its_class_and_files_inside_the_scope_are_not_asked_for(self):
        found = referral.classify(dict(SCOPE, **{"class": "scope"}), ["apps/mobile"])
        self.assertEqual((found["class"], found["files"], found["finding"]), ("scope", API, "The server writes late."))
        self.assertEqual(referral.classify({"class": "product", "question": "Which wins?"})["class"], "product")
        self.assertEqual(referral.classify({"class": "scope", "files": ["apps/mobile/a.ts"]}, ["apps/mobile"])["class"], "other")
        self.assertEqual(referral.classify(dict(files=["/etc/passwd", "../x", "-rf"]))["class"], "other")

    def test_a_report_written_before_the_class_existed_is_read_by_what_it_says(self):
        old = dict(observed="PushService.register (apps/api/src/services/push.ts) upserts; packages/contracts/src/bodies.ts is "
                            "strict. All of these files are outside this task's scope (apps/mobile).")
        self.assertEqual(referral.classify(old, ["apps/mobile"])["files"], API)
        self.assertEqual(referral.classify(dict(observed="apps/api/src/services/push.ts upserts."))["class"], "other")
        self.assertEqual(referral.classify(dict(question="Which session wins?"))["class"], "product")

    def test_what_the_developer_wrote_is_found_under_each_of_its_names(self):
        with tempfile.TemporaryDirectory() as scratch:
            area = Path(scratch)
            (area / "outbox").mkdir()
            find = lambda: referral.written({}, "a", area=lambda cfg, action: area)
            self.assertIsNone(find())
            (area / "outbox/incidental-d1.json").write_text(json.dumps(dict(request={}, signature="s")))
            (area / "outbox/d1.assessment").write_text(json.dumps(dict(observed="filed")))
            self.assertEqual(find(), dict(observed="filed"))
            (area / "outbox/referral-451.json").write_text(json.dumps(dict(reason="named")))
            self.assertEqual(find(), dict(reason="named"))
            (area / "outbox/referral.json").write_text(json.dumps({"class": "scope"}))
            self.assertEqual(find(), {"class": "scope"})


class RouteTests(unittest.TestCase):
    def reopened(self, report=SCOPE):
        state = journal()
        store = Store(state)

        def write(store_, snapshot, enabled, key, entry, change):
            change(store.state, store.state["migrationInventory"][key])
            return True
        log = []
        done = referral.reopen({}, store, state, lambda: True, write=write, clock=lambda: 50, read=said(**report), out=log.append)
        return done, store, log

    def case(self, store):
        entry = store.state["migrationInventory"]["451"]
        patcher = patch.object(referral, "written", said(**SCOPE))
        patcher.start()
        self.addCleanup(patcher.stop)
        return stop_rulings.case(dict(project="o/r"), store.state, 451, entry, entry["ownerDecision"], entry=True,
                                 words=lambda *a: None, load=lambda *a: None, thread=lambda *a, **k: None)

    def test_a_held_pull_request_with_a_scope_referral_gets_its_scope_case_once(self):
        done, store, log = self.reopened()
        own = store.state["migrationInventory"]["451"]["ownerDecision"]
        self.assertTrue(done)
        self.assertEqual((own.get("defect"), own["governor"], own["pr"], own["head"]), (None, "stop", 461, HEAD))
        self.assertIn("apps/api/src/services/push.ts", own["reason"])
        self.assertIn("hold reopened as a scope decision", log[0])
        for report in (dict(reason="the check is flaky"), {}):
            self.assertFalse(self.reopened(report)[0])
        ruled = journal()
        # The same files had their decision: no second case. Other files than those decided are a new one.
        ruled["migrationInventory"]["451"]["governorRulings"] = [dict(stage="stop", case="c", scopeCase=HEAD, choice="dismiss-as-debt",
                                                                      scopeFiles=sorted(API))]
        self.assertFalse(referral.reopen({}, Store(ruled), ruled, lambda: True, read=said(**SCOPE), out=log.append))
        other = dict(SCOPE, requestedScope=[*API, "apps/api/src/services/ports.ts"])
        self.assertTrue(referral.reopen({}, Store(ruled), ruled, lambda: True, read=said(**other), out=log.append))

    def test_the_case_offers_the_scope_first_says_no_turn_can_obey_and_offers_no_more_turns(self):
        _, store, _ = self.reopened()
        packet = self.case(store)
        facts = json.loads(packet["evidence"])
        self.assertEqual(packet["options"], ["grant-plan-scope", "dismiss-as-debt", "ask-product-question", "hold-for-process-repair"])
        self.assertEqual(facts["scopeRequest"], dict(files=API, finding="The server writes late.", reason="Needs a guard."))
        self.assertIn("an instruction not to refer cannot be obeyed and more turns are not offered", facts["question"])

    def test_a_grant_widens_the_repair_scope_within_its_bound_and_a_dismissal_files_the_work_as_debt(self):
        _, store, _ = self.reopened()
        packet = self.case(store)
        row = stop_rulings.apply_entry(dict(project="o/r"), store, 3, 451, packet,
                                       dict(route="implement", choice="grant-plan-scope", criterion="c", closure="Needed."), 60)
        entry = store.state["migrationInventory"]["451"]
        self.assertEqual((row["choice"], row["scopeCase"], "ownerDecision" in entry), ("grant-plan-scope", HEAD, False))
        self.assertEqual(review_repair.granted_files(store.state, 451), API)
        self.assertEqual(entry["governorBinding"]["statement"], "Needed.")
        referral.grant(entry, ["x/y.ts"], "c2", 70)
        referral.grant(entry, ["x/w.ts"], "c2b", 75)
        with self.assertRaisesRegex(Refused, "already widened 3 times"):
            referral.grant(entry, ["x/z.ts"], "c3", 80)
        self.assertIsNone(referral.scope_referral({}, store.state, 451, entry, read=said(**SCOPE)))
        debt = referral.debt_report(451, 461, dict(files=API, finding="The server writes late.", reason="Needs a guard."), "Deliver the client part.")
        self.assertIn("apps/api/src/services/push.ts", debt["title"])
        self.assertIn("Deliver the client part.", debt["observed"])


class TaskTests(unittest.TestCase):
    """A registered Task has a lead: its developer's scope referral is the lead's plan scope decision."""

    def state(self, **turn):
        dev = dict(dict(id="dev1", issue=7, stage="development", status="acknowledged", epoch=3, plan="p1"), **turn)
        task = dict(stage="development", active="dev1", approvedPlan="p1", criteria=["AC1"], resources=dict(files=["apps/mobile"]))
        return dict(project="o/r", epoch=3, actions=dict(dev1=dev), tasks={"7": task}, stages={"7/development": ["dev1"]},
                    migrationInventory={})

    def test_a_scope_referral_is_refused_as_the_plan_scope_refusal_the_lead_decides_and_any_other_referral_passes(self):
        from kit.runtime import scope_amendment, worker_receipts
        state, asks = self.state(), dict(target="referred-to-owner")
        with self.assertRaises(Refused) as refused:
            referral.lead_decides({}, state, state["actions"]["dev1"], asks, read=said(**dict(SCOPE, **{"class": "scope"})))
        reason = str(refused.exception)
        self.assertTrue(reason.startswith("a correction that needs files outside the plan is a plan scope decision"))
        self.assertTrue(reason.endswith(scope_amendment.MARK + ", ".join(API)), "files inside the plan are not asked for")
        turn = state["actions"]["dev1"]
        worker_receipts.record_refusal(turn, reason, 3, lambda: None)
        self.assertEqual(scope_amendment.refused_files(scope_amendment.refused_handoff(state, 7)), API)
        from kit.runtime.issue_team import refused_receipt_step
        self.assertIn("process-director amend-plan-scope 7 --add", refused_receipt_step(turn))
        passes = lambda state, request=asks, report=SCOPE: referral.lead_decides({}, state, state["actions"]["dev1"], request,
                                                                                 read=said(**report))
        self.assertIsNone(passes(self.state(), request=dict(target="approved")))
        self.assertIsNone(passes(self.state(), report={"class": "product", "question": "Which wins?"}))
        self.assertIsNone(passes(self.state(), report={}), "nothing written: the referral stands as it is")
        self.assertIsNone(passes(self.state(scopeReverts=1)), "the lead kept the plan: the referral goes on to its stop")
        self.assertIsNone(passes(self.state(repairPr=461)), "an existing pull request has no lead scope: the Governor decides")
        widened = self.state()
        widened["tasks"]["7"]["scopeAmendments"] = [dict(files=["a"]), dict(files=["b"])]
        self.assertIsNone(passes(widened), "the lead's bound is reached: the stop decides")
        self.assertIn("the Task's lead decides the plan scope", referral.TASK_NOTE)

    def test_a_product_referral_gives_the_governor_case_the_developers_question(self):
        state = self.state(status="settled", disposition="referred-to-owner")
        own = dict(stage="development", resume="development", governor="stop", stopped="the development worker referred it",
                   asked="7-dev1", receipt="dev1")
        state["tasks"]["7"].update(stage="owner-decision", ownerDecision=own)
        asked = said(**{"class": "product", "question": "Which session wins on a second device?", "reason": "AC2 is silent."})
        self.assertEqual(referral.product_referral({}, state, 7, read=asked)["question"], "Which session wins on a second device?")
        self.assertIsNone(referral.product_referral({}, state, 7, read=said(**SCOPE)))
        self.assertIsNone(referral.product_referral({}, self.state(), 7, read=asked), "the turn has not referred")
        with patch.object(referral, "written", asked):
            packet = stop_rulings.case(dict(project="o/r"), state, 7, state["tasks"]["7"], own, words=lambda *a: None,
                                       load=lambda *a: None)
        facts = json.loads(packet["evidence"])
        self.assertEqual(facts["referredQuestion"], dict(question="Which session wins on a second device?", developerReason="AC2 is silent."))
        self.assertIn("The last development turn referred a product decision, in referredQuestion. ask-product-question", facts["question"])
        with patch.object(referral, "written", said()):
            self.assertNotIn("referredQuestion", json.loads(stop_rulings.case(
                dict(project="o/r"), state, 7, state["tasks"]["7"], own, words=lambda *a: None, load=lambda *a: None)["evidence"]))


class UndecidedTests(unittest.TestCase):
    """A scope decision is a real choice: it gets a Governor turn of its own, and failing that the owner is asked."""

    def packet(self, **facts):
        return dict(issue=451, action="stop/pr/x/9", evidence=json.dumps(dict(dict(question="q"), **facts)),
                    options=[stop_rulings.GRANT_SCOPE, stop_rulings.HOLD])

    def test_each_kind_of_decision_gets_one_turn_beyond_the_spent_budget_and_a_plain_stop_gets_none(self):
        from kit.runtime.dispatch import BudgetExhausted
        kinds = [stop_rulings.kind(self.packet(**{key: dict(files=["a"])})) for key in
                 ("scopeRequest", "referredQuestion", "referredComment", "other")]
        self.assertEqual((kinds[0][:6], kinds[1:]), ("scope:", ["product", "comment", None]))
        # One scope turn for each set of files, whatever their order; another set is another decision.
        self.assertEqual(stop_rulings.kind(self.packet(scopeRequest=dict(files=["b", "a"]))),
                         stop_rulings.kind(self.packet(scopeRequest=dict(files=["a", "b"]))))
        self.assertNotEqual(kinds[0], stop_rulings.kind(self.packet(scopeRequest=dict(files=["b"]))))
        self.assertIsNone(stop_rulings.kind(dict(evidence="not json")))
        state = journal()
        state["migrationInventory"]["451"]["ownerTurns"] = dict(development=3)
        store, tries = Store(state), []

        def spent(*a, **k):
            tries.append(1)
            if not store.state["migrationInventory"]["451"].get("ownerTurns", {}).get("governor"):
                raise BudgetExhausted("stage limit reached")
            return dict(route="implement", choice=stop_rulings.GRANT_SCOPE)
        cfg = dict(machine="m", governorEvidence="/e")
        with patch("kit.runtime.governor.decide_case", spent):
            ruled = stop_rulings.decide(cfg, store, state, None, None, None, self.packet(scopeRequest=dict(files=API)))
            self.assertEqual((ruled["choice"], len(tries)), (stop_rulings.GRANT_SCOPE, 2))
            entry = store.state["migrationInventory"]["451"]
            asked = stop_rulings.kind(self.packet(scopeRequest=dict(files=API)))
            self.assertEqual((entry["kindTurns"], entry["ownerTurns"]), ([asked], dict(development=3, governor=1)))
            self.assertEqual(stop_rulings.decide(cfg, store, state, None, None, None, self.packet())["route"], "implement")
        self.assertFalse(stop_rulings.grant_kind(store, 3, 451, asked), "one turn for each kind, no more")
        self.assertTrue(stop_rulings.grant_kind(store, 3, 451, "scope:b"))
        self.assertTrue(stop_rulings.grant_kind(store, 3, 451, "scope:c"))
        self.assertFalse(stop_rulings.grant_kind(store, 3, 451, "scope:d"), "three sets of files at most")
        self.assertFalse(stop_rulings.grant_kind(store, 3, 451, None))
        with patch("kit.runtime.governor.decide_case", side_effect=BudgetExhausted("stage limit reached")):
            plain = stop_rulings.decide(cfg, Store(journal()), journal(), None, None, None, self.packet())
            again = stop_rulings.decide(cfg, store, state, None, None, None, self.packet(scopeRequest=dict(files=API)))
        # A Governor with no turn left gets one further allowance, then the process's forward default: nobody is asked.
        self.assertEqual((plain["route"], plain["choice"], again["route"]), ("implement", stop_rulings.RESUME_TURNS, "implement"))

    def asked(self, result):
        state = journal(defect=False)
        state["migrationInventory"]["451"]["ownerDecision"].pop("defect")
        store, queued = Store(state), []
        scope = dict(files=API, finding="The server writes late.", reason="Needs a guard.")
        done = referral.ask_owner(dict(project="o/r"), store, state, 451, self.packet(scopeRequest=scope), result,
                                  queue=lambda cfg, store_, epoch, packet, ruling: queued.append((packet, ruling)) or "q1")
        return done, store, queued

    def test_a_scope_the_governor_did_not_decide_is_put_to_the_owner_and_is_no_defect_hold(self):
        done, store, queued = self.asked(dict(route="owner", reason=stop_rulings.NO_TURNS))
        own = store.state["migrationInventory"]["451"]["ownerDecision"]
        self.assertTrue(done)
        packet, ruling = queued[0]
        self.assertEqual(packet["options"], [referral.GRANT_FILES, referral.AS_DEBT, referral.KEEP])
        self.assertEqual((packet["action"], own["ownerChoice"]), (referral.owner_action(own),) * 2)
        self.assertIn("needs files outside the repair's scope: " + ", ".join(API), packet["evidence"])
        self.assertIn("the Governor's own turns for this Task are used up", packet["evidence"])
        self.assertEqual((ruling["route"], own.get("defect"), own["scopeAsked"]["files"]), ("owner", None, API))
        self.assertIn("waits for the owner's scope decision", own["reason"])
        self.assertFalse(self.asked(dict(route="implement", choice=stop_rulings.HOLD, closure="cannot tell"))[0], "a hold refuses the scope")
        self.assertFalse(self.asked(dict(route="implement", choice=stop_rulings.GRANT_SCOPE))[0], "a ruling is carried out")
        state = journal()
        self.assertFalse(referral.ask_owner({}, Store(state), state, 451, self.packet(), dict(route="owner"), queue=self.fail),
                         "a stop that names no files is not a scope choice")

    def test_the_owners_answer_grants_the_files_files_the_debt_or_keeps_the_hold(self):
        def answer(choice):
            _, store, queued = self.asked(dict(route="owner", reason=stop_rulings.NO_TURNS))
            state, rec = store.state, dict(issue=451)
            details = dict(action=queued[0][0]["action"], options=queued[0][0]["options"])
            self.assertFalse(referral.stale(state, rec, details))
            referral.apply(state, rec, details, choice, clock=lambda: 90)
            return state, state["migrationInventory"]["451"], rec, details
        state, entry, rec, details = answer(referral.GRANT_FILES)
        self.assertEqual((rec["applied"], referral.granted(entry), entry.get("ownerDecision")), (True, API, None))
        self.assertEqual((entry["governorRulings"][-1]["choice"], entry["governorRulings"][-1]["owner"], entry["slotWait"]),
                         (stop_rulings.GRANT_SCOPE, True, 90))
        self.assertTrue(referral.stale(state, rec, details), "answered: the Alert is no longer current")
        state, entry, rec, _ = answer(referral.AS_DEBT)
        self.assertEqual((entry["governorRulings"][-1]["choice"], entry.get("ownerDecision")), (stop_rulings.DISMISS, None))
        self.assertIn("backlog debt", entry["governorBinding"]["statement"])
        with tempfile.TemporaryDirectory() as scratch:
            key = referral.file_owner_debt(dict(witness=str(Path(scratch) / "w.json")), state, entry, 451)
        self.assertEqual((state["incidentalFindings"][key]["status"], "ownerDebt" in entry), ("awaiting-architect", False))
        state, entry, rec, _ = answer(referral.KEEP)
        self.assertEqual((entry["ownerDecision"]["held"], "ownerChoice" in entry["ownerDecision"], rec["applied"]), (True, False, True))
        self.assertNotIn("choice", entry["governorRulings"][-1])


class TaskChoiceTests(unittest.TestCase):
    """A registered Task's undecided scope case reaches its owner the same way: one pass, one Alert, three answers."""

    def journal(self):
        decision = dict(approved="old", criteria=["It works."], source="lead", reason="first",
                        resources=dict(files=["infra/main.tf"], sql=False, heavy=False))
        own = dict(stage="refinement", resume="plan", governor="stop", stopped="the successor plan needs infra/outputs.tf",
                   reason="the successor plan needs infra/outputs.tf", asked="stop7", receipt="ref1", at=40, noticed=True,
                   scope=["infra/outputs.tf"])
        task = dict(stage="owner-decision", active=None, candidatePlan="cand", criteria=["It works."], scopeDecision="dec",
                    scopeDecisions=dict(dec=decision), resources=decision["resources"], scopeAmendments=[], ownerDecision=own,
                    governorRulings=[])
        return dict(project="o/r", epoch=3, owner=dict(machine="m", terminal="t0"), actions={}, stages={}, landedTasks={},
                    tasks={"7": task}, migrationInventory={}, questions={})

    def ruled(self, result):
        store, queued = Store(self.journal()), []

        def queue(cfg, store_, epoch, packet, ruling):
            queued.append(packet)
            return "q1"
        with patch("kit.runtime.stop_rulings.decide", return_value=result), patch("kit.runtime.alerts.queue_question", queue), \
                patch("kit.runtime.stop_rulings.ruling_target", return_value={}), patch("kit.runtime.stop_rulings.reexamine", return_value=None):
            stop_rulings.rule(dict(machine="m", project="o/r"), store, None, evaluate=lambda packet: None, clock=lambda: 50,
                              build=lambda cfg, state, issue, task, own, **k: dict(
                                  issue=issue, action="stop/task/stop7/0", options=[stop_rulings.GRANT_SCOPE, stop_rulings.HOLD],
                                  evidence=json.dumps(dict(scopeRequest=dict(files=own["scope"])))))
        return store, queued

    def test_the_ruling_pass_asks_the_owner_once_and_the_task_is_no_defect_hold_while_it_waits(self):
        store, queued = self.ruled(dict(route="owner", reason=stop_rulings.NO_TURNS))
        own = store.state["tasks"]["7"]["ownerDecision"]
        self.assertEqual(len(queued), 1)
        self.assertEqual((queued[0]["action"], queued[0]["options"]),
                         ("scope-choice/task/7/stop7/40", [referral.GRANT_FILES, referral.AS_DEBT, referral.KEEP]))
        self.assertIn("Task #7 is stopped at refinement: its plan needs files beyond its recorded scope decision: infra/outputs.tf",
                      queued[0]["evidence"])
        self.assertEqual((own["ownerChoice"], own.get("defect"), store.state["tasks"]["7"]["stage"]),
                         ("scope-choice/task/7/stop7/40", None, "owner-decision"))
        again = []
        with patch("kit.runtime.stop_rulings.decide", side_effect=AssertionError("no second case")), \
                patch("kit.runtime.stop_rulings.ruling_target", return_value={}), patch("kit.runtime.stop_rulings.reexamine", return_value=None):
            stop_rulings.rule(dict(machine="m", project="o/r"), store, None, evaluate=lambda packet: None, clock=lambda: 60,
                              build=lambda *a, **k: again.append(1))
        self.assertEqual(again, [], "it waits for the answer: no new case and no second Alert")
        ruled, _ = self.ruled(dict(route="implement", choice=stop_rulings.HOLD, closure="cannot tell"))
        self.assertNotIn("ownerChoice", (ruled.state["tasks"]["7"].get("ownerDecision") or {}), "a hold on a scope choice is a refusal")

    def test_each_answer_is_routed_through_the_alert_answers_as_for_an_existing_pull_request(self):
        from kit.runtime import alerts

        def answer(choice):
            store, queued = self.ruled(dict(route="owner", reason=stop_rulings.NO_TURNS))
            state, rec = store.state, dict(issue=7)
            details = dict(action=queued[0]["action"], options=queued[0]["options"])
            self.assertFalse(alerts.question_is_stale(state, rec, details))
            with patch("kit.runtime.owner_stop.exhausted_stages", return_value=[]):
                alerts.apply_owner_park(state, rec, details, choice)
            return state, state["tasks"]["7"], rec, details
        state, task, rec, details = answer(referral.GRANT_FILES)
        self.assertEqual((rec["applied"], task["stage"], task.get("ownerDecision"), task["slotWait"] > 0), (True, "plan", None, True))
        self.assertEqual(task["resources"]["files"], ["infra/main.tf", "infra/outputs.tf"])
        self.assertEqual((task["scopeAmendments"][-1]["owner"], task["governorRulings"][-1]["choice"], task["governorRulings"][-1]["owner"]),
                         (details["action"], stop_rulings.GRANT_SCOPE, True))
        self.assertIn("The product owner granted these files to the plan's scope decision: infra/outputs.tf",
                      task["governorBinding"]["statement"])
        self.assertTrue(referral.stale(state, rec, details))
        state, task, rec, _ = answer(referral.AS_DEBT)
        self.assertEqual((task["stage"], task["resources"]["files"], task["governorRulings"][-1]["choice"]),
                         ("plan", ["infra/main.tf"], stop_rulings.DISMISS))
        self.assertIn("Work outside the plan scope of Task #7: infra/outputs.tf", task["ownerDebt"]["report"]["title"])
        with tempfile.TemporaryDirectory() as scratch:
            cfg, snapshot = dict(witness=str(Path(scratch) / "w.json")), json.loads(json.dumps(state))

            def write(store_, snap, enabled, key, old, change):
                change(state, state["tasks"][key])
                return True
            self.assertTrue(referral.reopen(cfg, Store(state), snapshot, lambda: True, task_write=write, read=said()))
        self.assertEqual(([row["status"] for row in state["incidentalFindings"].values()], "ownerDebt" in task),
                         (["awaiting-architect"], False))
        state, task, rec, _ = answer(referral.KEEP)
        self.assertEqual((task["stage"], task["ownerDecision"]["held"], "ownerChoice" in task["ownerDecision"], rec["applied"]),
                         ("owner-decision", True, False, True))



class RefusedScopeTests(unittest.TestCase):
    """A Governor answer that refuses a scope is a decision: the Task goes on without the file, nobody is asked."""

    def ruled(self, result, scope=("lib/extra.py",)):
        decision = dict(approved="old", criteria=["It works."], source="lead", reason="first",
                        resources=dict(files=["lib/main.py"], sql=False, heavy=False))
        own = dict(stage="development", resume="development", governor="stop", stopped="the developer asks for lib/extra.py",
                   reason="the developer asks for lib/extra.py", asked="stop7", receipt="ref1", at=40, noticed=True, scope=list(scope))
        task = dict(stage="owner-decision", active=None, candidatePlan="cand", approvedPlan="plan1", artifact="art1",
                    criteria=["It works."], scopeDecision="dec", scopeDecisions=dict(dec=decision), resources=decision["resources"],
                    scopeAmendments=[], ownerDecision=own, governorRulings=[])
        state = dict(project="o/r", epoch=3, owner=dict(machine="m", terminal="t0"), actions={}, stages={}, landedTasks={},
                     tasks={"7": task}, migrationInventory={}, questions={}, incidentalFindings={})
        store, queued = Store(state), []
        options = [stop_rulings.GRANT_SCOPE, stop_rulings.RESUME_TURNS, stop_rulings.PRODUCT, stop_rulings.HOLD]
        with tempfile.TemporaryDirectory() as scratch, \
                patch("kit.runtime.stop_rulings.decide", return_value=result), \
                patch("kit.runtime.alerts.queue_question", lambda cfg, store_, epoch, packet, ruling: queued.append(packet) or "q1"), \
                patch("kit.runtime.stop_rulings.ruling_target", return_value={}), patch("kit.runtime.stop_rulings.reexamine", return_value=None):
            stop_rulings.rule(dict(machine="m", project="o/r", witness=str(Path(scratch) / "w.json")), store, None,
                              evaluate=lambda packet: None, clock=lambda: 50,
                              build=lambda cfg, state_, issue, task_, own_, **k: dict(
                                  issue=issue, action="stop/task/stop7/0", options=options, criteria=["It works."],
                                  evidence=json.dumps(dict(scopeRequest=dict(files=own_["scope"])))))
        return store.state["tasks"]["7"], queued

    def test_a_hold_for_process_repair_on_a_scope_case_is_a_refusal_not_a_question_to_the_owner(self):
        from kit.runtime import base_refresh
        task, queued = self.ruled(dict(route="implement", choice=stop_rulings.HOLD,
                                       closure="No scope is granted: the checkout lacks a change already merged on main."))
        self.assertEqual(queued, [], "no Alert is raised")
        self.assertEqual((task["stage"], "ownerChoice" in (task.get("ownerDecision") or {}), task["resources"]["files"]),
                         ("development", False, ["lib/main.py"]))
        self.assertEqual(task["governorRulings"][-1]["choice"], stop_rulings.RESUME_TURNS)
        self.assertTrue(base_refresh.due(task), "the next development dispatch refreshes the base")

    def test_a_plain_refusal_on_a_scope_case_goes_on_without_the_file_and_asks_nobody(self):
        from kit.runtime import base_refresh
        task, queued = self.ruled(dict(route="implement", choice=stop_rulings.RESUME_TURNS, criterion="It works.",
                                       closure="The criteria are met without lib/extra.py."))
        self.assertEqual(queued, [])
        self.assertEqual((task["stage"], task["resources"]["files"], task["governorRulings"][-1]["choice"]),
                         ("development", ["lib/main.py"], stop_rulings.RESUME_TURNS))
        self.assertTrue(base_refresh.due(task))

    def test_a_grant_goes_to_plan_and_an_explicit_owner_route_is_still_asked(self):
        task, queued = self.ruled(dict(route="implement", choice=stop_rulings.GRANT_SCOPE, criterion="It works.",
                                       closure="The criteria need lib/extra.py."))
        self.assertEqual((queued, task["governorRulings"][-1]["case"]), ([], "stop/task/stop7/0"), "a grant is carried out, nobody is asked")
        task, queued = self.ruled(dict(route="owner", reason="three scope decisions were already made"))
        self.assertEqual((len(queued), task["stage"]), (1, "owner-decision"))

    def test_a_hold_on_a_case_that_names_no_files_is_held_forward_as_before(self):
        task, queued = self.ruled(dict(route="implement", choice=stop_rulings.HOLD, closure="a process defect"), scope=())
        self.assertEqual((queued, task["governorRulings"][-1]["choice"]), ([], stop_rulings.RESUME_TURNS))


if __name__ == "__main__":
    unittest.main()
