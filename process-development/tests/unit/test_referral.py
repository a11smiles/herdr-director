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
        ruled["migrationInventory"]["451"]["governorRulings"] = [dict(stage="stop", case="c", scopeCase=HEAD)]
        self.assertFalse(referral.reopen({}, Store(ruled), ruled, lambda: True, read=said(**SCOPE), out=log.append))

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
        with self.assertRaisesRegex(Refused, "already widened 2 times"):
            referral.grant(entry, ["x/z.ts"], "c3", 80)
        self.assertIsNone(referral.scope_referral({}, store.state, 451, entry, read=said(**SCOPE)))
        debt = referral.debt_report(451, 461, dict(files=API, finding="The server writes late.", reason="Needs a guard."), "Deliver the client part.")
        self.assertIn("apps/api/src/services/push.ts", debt["title"])
        self.assertIn("Deliver the client part.", debt["observed"])


if __name__ == "__main__":
    unittest.main()
