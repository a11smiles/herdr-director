"""An existing PR with no turns left is parked for its owner: its slot is freed, intake passes it over, a push resumes it."""
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime import owner_park
from kit.runtime.director import occupied_issues
from kit.runtime.dispatch import BudgetExhausted, Refused, exhausted_stages, reserve
from kit.runtime.owner_park import closed_stage, live_head, notice, park_exhausted, parked, post_notice
from kit.runtime.scope_intake import carry_history, register_selected
from test_effects import MemoryStore

HEAD, NEXT = "a" * 40, "b" * 40


def spent(store, stage="qa", turns=5, issue=7, **last):
    """An existing PR #81 for the issue whose stage has used every turn, with an acknowledged lead."""
    state = store.state
    state.update(owner=dict(machine="m"), issueTeams={str(issue): "lead"},
                 migrationInventory={str(issue): dict(next="resume-existing-pr", pr=81, head=HEAD, row=dict(issue=issue, status="Not Ready", parent=9))})
    state["actions"]["lead"] = dict(id="lead", epoch=1, issue=issue, stage="issue-team", status="acknowledged")
    for n in range(turns):
        key = f"{stage}{n}"
        state["actions"][key] = dict(id=key, epoch=1, issue=issue, stage=stage, status="settled", disposition="revision-required",
                                     existingPr=81, inputHead="c" * 40, settledAt=n, cause=key)
        state["stages"].setdefault(f"{issue}/{stage}", []).append(key)
    state["actions"][f"{stage}{turns - 1}"].update(last)
    return state


class ParkTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.binding = dict(slug="o/r", root=".")
        self.post, self.head, self.ask = Mock(), Mock(return_value=HEAD), Mock(return_value=None)

    def advance(self, clock=100):
        return park_exhausted({}, self.store, self.binding, self.store.read()[1], lambda: True, post=self.post, head=self.head,
                              clock=lambda: clock, ask=self.ask)

    def test_a_park_that_asked_its_owner_is_withdrawn_for_the_governor_and_its_alert_goes_stale(self):
        state = spent(self.store)
        own = dict(pr=81, head=HEAD, stage="qa", reason=owner_park.LIMIT, at=100, noticed=True, alert="question")
        state["migrationInventory"]["7"]["ownerDecision"] = own
        packet = owner_park.alert_packet(state, 7, own)
        self.assertEqual((packet["action"], packet["options"]), (f"owner-park/81/{HEAD}/100", [owner_park.RESUME, owner_park.HOLD]))
        details, rec = dict(action=packet["action"], options=packet["options"]), dict(issue=7)
        self.assertFalse(owner_park.stale(state, rec, details))
        self.assertTrue(owner_park.stale(state, rec, dict(details, action=f"owner-park/81/{NEXT}/100")))
        self.assertFalse(owner_park.stale(state, rec, dict(action="owner-stop/x")))
        self.assertTrue(self.advance(clock=200))
        state = self.store.state
        own = state["migrationInventory"]["7"]["ownerDecision"]
        self.assertEqual((own["governor"], own["stopped"], own["at"], "alert" in own),
                         ("stop", "the qa turn budget is used up", 200, False))
        self.assertTrue(owner_park.stale(state, rec, details))
        owner_park.apply(state, rec, details, owner_park.RESUME)
        self.assertNotIn("applied", rec)
        self.assertFalse(self.advance(clock=250))
        self.assertEqual((self.ask.call_count, self.post.call_count), (0, 0))
        with self.subTest("a park the owner chose to keep stands, and an answer to a current Alert is still applied"):
            entry = state["migrationInventory"]["7"]
            entry["ownerDecision"] = dict(pr=81, head=HEAD, stage="qa", reason=owner_park.LIMIT, at=100, noticed=True, alert="q")
            owner_park.apply(state, rec, details, "something else")
            owner_park.apply(state, rec, details, owner_park.HOLD)
            self.assertEqual((rec, entry["ownerDecision"]["held"]), (dict(issue=7, applied=True), True))
            self.assertFalse(self.advance(clock=260))
            owner_park.apply(state, rec, details, owner_park.RESUME)
            self.assertEqual((entry.get("ownerDecision"), entry["ownerTurns"], entry["row"]["resumedHead"]), (None, dict(qa=5), HEAD))
        with self.subTest("a park the Governor had no turn left for stays with its owner: one notice, then one Alert"):
            state = spent(MemoryStore())
            self.store.state = state
            state["migrationInventory"]["7"]["ownerDecision"] = dict(pr=81, head=HEAD, stage="development", governorSpent=True, at=300,
                                                                      stopped="it referred the correction without delivering a change",
                                                                      reason="it referred the correction, and nobody has a turn")
            self.post.reset_mock()
            self.ask.return_value = "question"
            self.assertTrue(self.advance(clock=310))
            self.assertTrue(self.advance(clock=320))
            own = self.store.state["migrationInventory"]["7"]["ownerDecision"]
            self.assertEqual((own.get("governor"), own["noticed"], own["alert"], self.post.call_count, self.ask.call_count),
                             (None, True, "question", 1, 1))
            self.assertFalse(self.advance(clock=330))

    def test_a_pr_with_no_turns_left_is_parked_for_the_governor_its_team_released_and_nobody_asked(self):
        spent(self.store)
        self.assertTrue(self.advance())
        entry = self.store.state["migrationInventory"]["7"]
        self.assertEqual({k: entry["ownerDecision"][k] for k in ("pr", "head", "stage", "rejection", "governor", "stopped")},
                         dict(pr=81, head=HEAD, stage="qa", rejection="qa4", governor="stop", stopped="the qa turn budget is used up"))
        self.assertEqual((self.store.state["actions"]["lead"]["status"], self.store.state["actions"]["lead"]["disposition"]),
                         ("settled", "owner-decision"))
        self.assertFalse(self.advance())
        self.assertEqual((self.post.call_count, self.ask.call_count), (0, 0))

    def test_a_defect_is_told_once_a_failed_notice_is_tried_again_and_a_pushed_head_ends_the_park(self):
        state = spent(self.store)
        state["migrationInventory"]["7"]["governorRulings"] = [dict(stage="stop", case=f"stop/pr/81-{HEAD}/{n}", at=n, choice="resume-with-turns")
                                                               for n in range(2)]
        with patch("builtins.print") as said:
            self.advance()
            self.post.side_effect = Refused("no network")
            self.assertFalse(self.advance())
            self.post.side_effect = None
            self.assertTrue(self.advance())
        self.assertIn("This is a defect in the process", said.call_args_list[0].args[0])
        self.assertIn("no answer is needed", self.post.call_args.args[2])
        self.assertFalse(self.advance(clock=200))
        self.head.assert_not_called()
        self.assertTrue(self.advance(clock=500))
        self.assertTrue(parked(self.store.state["migrationInventory"]["7"]))
        self.head.return_value = NEXT
        self.assertTrue(self.advance(clock=900))
        entry = self.store.state["migrationInventory"]["7"]
        self.assertEqual((entry.get("ownerDecision"), entry["ownerTurns"], entry["row"]["resumedHead"]), (None, dict(qa=5), NEXT))
        self.assertEqual(exhausted_stages(self.store.state, {}, 7, ["qa"]), [])
        self.store.state["actions"]["qa4"]["disposition"] = "approved"
        action = reserve(self.store.state, 7, "qa", "existing-pr-qa/next", 1, existing_qa=NEXT)
        self.assertEqual(action["ordinal"], 6)
        self.assertFalse(self.advance(clock=1300))
        self.ask.assert_not_called()

    def test_a_pr_with_turns_left_a_worker_out_or_nothing_owed_is_left_alone(self):
        state = spent(self.store, turns=4)
        entry = state["migrationInventory"]["7"]
        self.assertIsNone(closed_stage(state, 7, entry))
        state = spent(MemoryStore())
        state["actions"]["qa4"]["status"] = "acknowledged"
        self.assertIsNone(closed_stage(state, 7, entry))
        state = spent(MemoryStore(), inputHead=HEAD, disposition="approved")
        self.assertIsNone(closed_stage(state, 7, entry))
        state = spent(MemoryStore(), turns=2, disposition="exhausted")
        self.assertEqual(closed_stage(state, 7, entry), "qa")
        state = spent(MemoryStore(), stage="development")
        state["migrationInventory"]["7"]["securityReview"] = dict(action="s", verdict="fail", head=HEAD)
        state["actions"]["s"] = dict(id="s", issue=7, stage="security", status="settled", assessment="x", head=HEAD, epoch=1,
                                     disposition="revision-required")
        self.assertEqual(closed_stage(state, 7, state["migrationInventory"]["7"]), "development")

    def test_a_correction_the_developer_referred_without_a_change_is_parked_for_the_governor_with_its_own_reason(self):
        state = spent(self.store, stage="development", turns=2, disposition="referred-to-owner", repairPr=81, inputHead=HEAD)
        entry = state["migrationInventory"]["7"]
        entry["securityReview"] = dict(action="s", verdict="fail", head=HEAD)
        state["actions"]["s"] = dict(id="s", issue=7, stage="security", status="settled", assessment="x", head=HEAD, epoch=1,
                                     disposition="revision-required")
        self.assertTrue(owner_park.referred(state, 7, entry, "development"))
        self.assertFalse(owner_park.referred(state, 7, dict(entry, head=NEXT), "development"))
        self.assertTrue(self.advance())
        own = self.store.state["migrationInventory"]["7"]["ownerDecision"]
        self.assertEqual((own["stage"], own["stopped"], own["governor"]), ("development", owner_park.REFERRED, "stop"))
        self.assertEqual(self.store.state["actions"]["lead"]["disposition"], "owner-decision")
        body = notice(entry, own, None)
        self.assertIn("no answer is needed. Work here stopped: it referred the correction without delivering a change", body)
        self.assertNotIn("turn budget", body)
        with self.subTest("a referral the Governor ruled on is sent again and no longer closes the head"):
            entry["ruledReferral"] = "development1"
            self.assertFalse(owner_park.referred(state, 7, entry, "development"))


class NoticeTests(unittest.TestCase):
    def test_the_notice_names_the_security_review_and_is_posted_once_per_head(self):
        own = dict(pr=81, head=HEAD, stage="development", reason="stage limit reached")
        body = notice(dict(securityReview=dict(action="s" * 64, review=99)), own, dict(id="s" * 64, stage="security"))
        self.assertIn("from security (receipt `ssssssssssss`, review 99)", body)
        self.assertNotIn("last rejection", notice({}, own, None))
        calls = []
        def run(argv, **options):
            calls.append((argv, options.get("input")))
            return SimpleNamespace(returncode=0, stdout='{"comments":[{"body":"old"}]}')
        post_notice(dict(slug="o/r", root="."), 7, body, run=run)
        self.assertEqual((calls[1][0][:4], calls[1][1]), (["gh", "issue", "comment", "7"], body))
        seen = lambda argv, **options: SimpleNamespace(returncode=0, stdout='{"comments":[{"body":%s}]}' % __import__("json").dumps(body))
        calls.clear()
        post_notice(dict(slug="o/r", root="."), 7, body, run=lambda argv, **options: calls.append(argv) or seen(argv))
        self.assertEqual(len(calls), 1)
        with self.assertRaisesRegex(Refused, "could not be read"):
            post_notice(dict(slug="o/r", root="."), 7, body, run=lambda *a, **k: SimpleNamespace(returncode=1, stdout=""))

    def test_the_live_head_is_read_only_from_an_open_pr(self):
        def run(reply, code=0):
            return lambda *a, **k: SimpleNamespace(returncode=code, stdout=reply)
        binding = dict(slug="o/r", root=".")
        self.assertEqual(live_head(binding, 81, run=run('{"headRefOid":"%s","state":"OPEN"}' % NEXT)), NEXT)
        self.assertIsNone(live_head(binding, 81, run=run('{"headRefOid":"%s","state":"MERGED"}' % NEXT)))
        with self.assertRaisesRegex(Refused, "could not be read"):
            live_head(binding, 81, run=run("", 1))


class ReleasedSlotTests(unittest.TestCase):
    def parked_state(self):
        store = MemoryStore()
        spent(store)
        park_exhausted({}, store, dict(slug="o/r", root="."), store.read()[1], lambda: True, post=Mock(), head=Mock())
        return store

    def test_a_parked_pr_holds_no_slot_until_its_park_ends(self):
        state = self.parked_state().state
        self.assertEqual(occupied_issues(state, set()), set())
        state["migrationInventory"]["7"].pop("ownerDecision")
        # nobody works it yet: selection seats it in its turn, and its seated team then holds the slot
        self.assertEqual(occupied_issues(state, set()), set())
        state["actions"]["lead"] = dict(id="lead", issue=7, stage="issue-team", status="reserved", epoch=state["epoch"])
        state["issueTeams"] = {"7": "lead"}
        self.assertEqual(occupied_issues(state, set()), {7})

    def test_history_keeps_the_park_on_the_same_head_and_ends_it_with_fresh_turns_on_a_new_one(self):
        state = self.parked_state().state
        previous = state["migrationInventory"]["7"]
        same = dict(next="resume-existing-pr", pr=81, head=HEAD)
        carry_history(same, previous, dict(next="plan-only"), None, state, 7)
        self.assertTrue(parked(same))
        moved = dict(next="resume-existing-pr", pr=81, head=NEXT)
        carry_history(moved, dict(previous, ownerTurns=dict(security=2)), dict(next="plan-only"), None, state, 7)
        self.assertEqual((moved.get("ownerDecision"), moved["ownerTurns"]), (None, dict(security=2, qa=5)))
        with self.subTest("what the Governor ruled is kept, and its statement only for the head it was made on"):
            ruled = dict(previous, governorRulings=[dict(stage="stop", case="c")], ruledReferral="development4",
                         governorBinding=dict(head=HEAD, statement="s"))
            kept, other = dict(next="resume-existing-pr", pr=81, head=HEAD), dict(next="resume-existing-pr", pr=81, head=NEXT)
            carry_history(kept, ruled, dict(next="plan-only"), None, state, 7)
            carry_history(other, ruled, dict(next="plan-only"), None, state, 7)
            self.assertEqual((kept["governorRulings"], kept["ruledReferral"], kept["governorBinding"]["statement"]),
                             ([dict(stage="stop", case="c")], "development4", "s"))
            self.assertEqual((other["ruledReferral"], "governorBinding" in other), ("development4", False))

    def test_intake_passes_over_a_parked_pr_and_starts_the_next_task(self):
        store = self.parked_state()
        store.state.update(scopeIntake=dict(issue=15, since="2026-12-01T00:00:00+00:00"))
        waiting, changed = dict(issue=7, status="Not Ready", parent=9), dict(issue=7, status="Not Ready", parent=10)
        fresh = dict(issue=20, status="Planned", parent=9)
        tasks = {7: dict(id="I", state="OPEN", createdAt="2026-11-29T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=1)),
                 20: dict(id="J", state="OPEN", createdAt="2026-12-02T00:00:00Z", closedByPullRequestsReferences=dict(totalCount=0),
                          body="")}
        inspect = Mock(return_value=dict(next="resume-existing-pr", node="I", state="OPEN",
                                         pulls=[dict(state="OPEN", pr=81, head=HEAD)]))
        def scan(*rows):
            with tempfile.TemporaryDirectory() as tmp:
                return register_selected(dict(witness=tmp + "/head", machine="m"), store, dict(slug="r", root=tmp),
                                         dict(issues=list(rows), iteration="week"), [], 1, lambda: True, origin="startup",
                                         observe=lambda _, row: (tasks[row["issue"]], ["AC1"]), inspect=inspect,
                                         ready=lambda *_: True, clock=lambda: 60)
        self.assertEqual(scan(waiting)["next"], "no-eligible-task")
        inspect.assert_not_called()
        result = scan(changed, fresh)
        self.assertEqual((result["next"], result["issue"]), ("dispatch", 20))
        self.assertEqual(inspect.call_count, 1)
        self.assertTrue(parked(store.state["migrationInventory"]["7"]))


if __name__ == "__main__":
    unittest.main()
