import contextlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime.admission import LaunchHeld
from kit.runtime.broker import CapacityFull
from kit.runtime.director_channel import DirectorChannel, mount_mailbox, mailbox
from kit.runtime.dispatch import Refused
from kit.runtime.reviews import ReviewStopped

OWNER = dict(machine="m", terminal="t1")
MODULE = "kit.runtime.director_channel."


def make_channel(scratch, state=None, **cfg):
    config = dict(project="o/r", machine="m", worktree=scratch, witness=scratch + "/head", workerImage="image",
                  directorSigningKey="key", targets=dict(development=dict(role="dev"), qa=dict(role="qa")))
    config.update(cfg)
    store = Mock()
    store.state = dict(owner=dict(OWNER), epoch=3, actions={}, tasks={})
    store.state.update(state or {})
    store.read.side_effect = lambda: (9, store.state)
    broker = Mock()
    broker.executor = {"development": Mock(name="send-development")}
    channel = DirectorChannel(config, store, broker, Mock(sign=Mock(return_value="sig")))
    return channel, store, broker


class ChannelCase(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = scratch.name
        self.channel, self.store, self.broker = make_channel(self.scratch)
        self.addCleanup(self.channel.close)


class DispatchTests(ChannelCase):
    def test_adopted_pull_requests_delegate_repair_or_qa_and_only_to_the_matching_role(self):
        channel, state = self.channel, dict(tasks={}, actions={}, migrationInventory={"5": dict(next="resume-existing-pr", pr=9)})
        area = Path(self.scratch)
        self.enterContext(patch("kit.runtime.issue_team.rejected_criterion", return_value=None))
        self.enterContext(patch("kit.runtime.issue_team.team_status", return_value=dict(stage="qa", nextAction=None)))
        with patch("kit.runtime.review_repair.rejection_for_assignment", return_value="rej") as rejection, \
                patch("kit.runtime.review_repair.delegate_repair", return_value="repaired") as repair:
            self.assertEqual(channel.dispatch_member(area, dict(issue=5, nonce="n"), state), "repaired")
            self.assertEqual(rejection.call_args.args[1], dict(next="resume-existing-pr", pr=9, issue=5))
            repair.assert_called_once_with(channel, 5, "rej")
            self.assertEqual(channel.dispatch_member(area, dict(issue=5, nonce="n", role="dev"), state), "repaired")
            with self.assertRaisesRegex(Refused, "delegated to the issue developer"):
                channel.dispatch_member(area, dict(issue=5, nonce="n", role="qa"), state)
        with patch("kit.runtime.review_repair.rejection_for_assignment", return_value=None), \
                patch("kit.runtime.reviewer_launch.delegate_existing_qa", return_value="qa-started") as qa:
            self.assertEqual(channel.dispatch_member(area, dict(issue=5, nonce="n", role="qa"), state), "qa-started")
            qa.assert_called_once_with(channel, 5)
            with patch("kit.runtime.review_repair.delegate_ci_repair", side_effect=Refused("existing PR evidence is delegated to QA")) as ci, \
                    patch("kit.runtime.review_repair.delegate_base_merge", return_value=None), \
                    self.assertRaisesRegex(Refused, "delegated to QA"):
                channel.dispatch_member(area, dict(issue=5, nonce="n", role="dev"), state)
            ci.assert_called_once_with(channel, 5)

    def test_a_registered_stage_is_dispatched_with_a_signed_event_and_stops_are_honoured(self):
        channel, broker = self.channel, self.broker
        state = dict(epoch=3, tasks={"5": {}}, migrationInventory={})
        area = Path(self.scratch)
        broker.apply.return_value = {"dispatched": 1}
        for name, bound, packet, guidance, outcome in (
                ("stage", (None, "development"), dict(issue=5, nonce="n1"), None, "event"),
                ("role", (None, "development"), dict(issue=5, nonce="n2", role="dev"), None, "event"),
                ("wrong role", (None, "development"), dict(issue=5, nonce="n3", role="qa"), None, "differs from the registered"),
                ("correction", (None, ("correct-finding", "rcpt")), dict(issue=5, nonce="n4", role="dev"), None, "correct"),
                ("no stage", (None, "mystery"), dict(issue=5, nonce="n5"), None, "no eligible worker stage"),
                ("recorded stop", (None, "development"), dict(issue=5, nonce="n6"), dict(next="route-owner-decision"), "recorded stop"),
                ("approved candidate", (None, "development"), dict(issue=5, nonce="n7"), dict(next="dispatch-approved-candidate"), "event"),
                ("drafting", (None, "refinement"), dict(issue=5, nonce="n8"), dict(next="submit-corrected-plan"), "no eligible"),
                ("existing action", (dict(stage="development", id="a1"), None), dict(issue=5, nonce="n9", role="dev"), None, "recovered")):
            with self.subTest(name), patch(MODULE + "bind_dispatch", return_value=bound), \
                    patch(MODULE + "stop_guidance", return_value=guidance), \
                    patch.object(channel, "recover_delivery", return_value="recovered") as recovered:
                broker.apply.reset_mock()
                if outcome == "event":
                    self.assertEqual(channel.dispatch_member(area, packet, state), {"dispatched": 1})
                    event, signature = broker.apply.call_args.args
                    self.assertEqual((event["operation"], event["stage"], event["cause"], event["epoch"]),
                                     ("dispatch", "development", "director/" + packet["nonce"], 3))
                    self.assertEqual(signature, "sig")
                elif outcome == "correct":
                    channel.dispatch_member(area, packet, state)
                    event = broker.apply.call_args.args[0]
                    self.assertEqual((event["operation"], event["receipt"]), ("correct-finding", "rcpt"))
                elif outcome == "recovered":
                    self.assertEqual(channel.dispatch_member(area, packet, state), "recovered")
                    broker.apply.assert_not_called()
                else:
                    error = ReviewStopped if outcome == "recorded stop" else Refused
                    with self.assertRaisesRegex(error, outcome):
                        channel.dispatch_member(area, packet, state)
                    broker.apply.assert_not_called()


class ReconcileTests(ChannelCase):
    def test_context_is_reconciled_once_per_request_and_recovers_reserved_launches_it_observes(self):
        channel = self.channel
        live = dict(epoch=3, owner=dict(OWNER), questions={"q1": dict(state="pending"), "q2": dict(state="answered"),
                                                           "q3": dict(state="pending", action="other")},
                    actions={"a1": dict(id="a1", issue=7, status="reserved"), "a2": dict(id="a2", issue=8, status="reserved"),
                             "a3": dict(id="a3", issue=9, status="done")})
        snapshot = ({"7": dict(receipt="a1", next="recover-dispatch"), "8": dict(receipt="other", next="recover-dispatch"),
                     "9": dict(receipt="a3", next="recover-dispatch")}, {})
        with patch.object(channel, "read_resume_sources", return_value=None) as read:
            self.assertIsNone(channel.reconcile_context("n1", live))
        with patch.object(channel, "read_resume_sources", return_value=snapshot) as read, \
                patch("kit.runtime.refill.dependency_waits", return_value=["k1", "k2"]), \
                patch("kit.runtime.refill.check_dependency_wait") as waits, \
                patch("kit.runtime.alerts.refresh_placement") as placement, \
                patch.object(channel, "recover_delivery") as recover:
            self.assertEqual(channel.reconcile_context("n1", live), snapshot)
            self.assertEqual([call.args[1:] for call in waits.call_args_list],
                             [("k1", live["owner"], 3), ("k2", live["owner"], 3)])
            self.assertEqual(waits.call_args.kwargs, dict(force=True))
            placement.assert_called_once_with(channel.cfg, self.store, "q1")
            recover.assert_called_once_with(live["actions"]["a1"], observation=snapshot[0]["7"])
            # the same request and owner reuses the measured snapshot without another readback
            self.assertEqual(channel.reconcile_context("n1", live), snapshot)
            read.assert_called_once()
            channel.reconcile_context("n2", live)
            self.assertEqual(read.call_count, 2)


class RecoverDeliveryTests(ChannelCase):
    def reserved(self, **over):
        action = dict(id="r1", issue=7, stage="development", status="reserved", transport="not-sent", epoch=3)
        action.update(over)
        self.store.state["actions"]["r1"] = action
        self.store.state["tasks"]["7"] = dict(active="r1")
        return action

    def test_settled_or_foreign_deliveries_are_returned_untouched_and_adopted_prs_are_relaunched_by_their_stage(self):
        channel, store = self.channel, self.store
        for action in (dict(status="done", transport="sent"), dict(status="reserved", transport="sent")):
            self.assertIs(channel.recover_delivery(action), action)
        store.read.assert_not_called()
        for name, extra, delegate in (("repair", dict(repairPr=4, trainRejection="rej"), "kit.runtime.review_repair.delegate_repair"),
                                      ("qa", dict(existingPr=4, stage="qa"), "kit.runtime.reviewer_launch.delegate_existing_qa")):
            action = self.reserved(**extra)
            for enabled, observed_transport in ((True, "not-sent"), (False, "not-sent"), (True, "sent")):
                with self.subTest(name, enabled=enabled, transport=observed_transport), \
                        patch.object(channel, "enabled", Mock(return_value=enabled)), \
                        patch(MODULE + "reconcile_launch", return_value=dict(status="reserved", transport=observed_transport)) as observe, \
                        patch("kit.runtime.herdr.find_launch", return_value="found") as find, \
                        patch(delegate) as relaunch:
                    self.assertEqual(channel.recover_delivery(action), action)
                    self.assertEqual(observe.call_args.args[1:3], ("r1", "m"))
                    self.assertEqual(observe.call_args.args[3]("key", "parent"), "found")
                    find.assert_called_once_with("key", "parent", self.scratch)
                    self.assertEqual(relaunch.called, enabled and observed_transport == "not-sent")
        # a repaired action owned by another machine or epoch is only reported
        stale = self.reserved(repairPr=4, epoch=2, trainRejection="rej")
        with patch(MODULE + "reconcile_launch") as observe:
            self.assertEqual(channel.recover_delivery(stale), stale)
            observe.assert_not_called()

    def test_a_not_sent_reservation_is_resent_only_by_the_owning_director_within_capacity(self):
        channel, store, broker = self.channel, self.store, self.broker
        action = self.reserved()
        observed = dict(action)
        send = broker.executor["development"]
        with patch(MODULE + "reconcile_launch", return_value=observed), patch(MODULE + "send_reserved", return_value="sent") as resend, \
                patch("kit.runtime.director.occupied_issues", return_value={7}) as occupied, \
                patch.object(channel, "enabled", Mock(return_value=True)):
            broker.capacity.return_value = (2, ["t"])
            broker.check_iteration = Mock()
            self.assertEqual(channel.recover_delivery(action), "sent")
            resend.assert_called_once_with(store, "r1", 3, send)
            broker.check_iteration.assert_called_once_with(7)
            # unobserved owner, task, epoch or stage leaves the recorded action alone
            for name, edit in (("owner", lambda s: s.update(owner=dict(machine="x", terminal="t"))),
                               ("task", lambda s: s["tasks"]["7"].update(active="other")),
                               ("epoch", lambda s: s["actions"]["r1"].update(epoch=1)),
                               ("stage", lambda s: s["actions"]["r1"].update(stage="plan"))):
                with self.subTest(name):
                    resend.reset_mock()
                    saved = json.loads(json.dumps(store.state))
                    edit(store.state)
                    self.assertEqual(channel.recover_delivery(action), store.state["actions"]["r1"])
                    resend.assert_not_called()
                    store.state.clear()
                    store.state.update(saved)
            # over capacity, a lost capacity or launch hold leaves the reservation unsent
            for name, cap, error in (("full", (1, ["t"]), None), ("over", (0, ["t"]), None),
                                     ("race", (2, ["t"]), CapacityFull("full")), ("hold", (2, ["t"]), LaunchHeld("held"))):
                with self.subTest(name):
                    broker.capacity.return_value = cap
                    occupied.return_value = {7} if name == "over" else {8}
                    resend.reset_mock(side_effect=True)
                    if error:
                        resend.side_effect = error
                    self.assertEqual(channel.recover_delivery(action), store.state["actions"]["r1"])
                    self.assertEqual(resend.called, error is not None)
        for name, observation, enabled in (("sent", dict(status="reserved", transport="sent"), True),
                                           ("settled", dict(status="done", transport="not-sent"), True),
                                           ("paused", dict(status="reserved", transport="not-sent"), False)):
            with self.subTest(name), patch(MODULE + "reconcile_launch", return_value=observation), \
                    patch.object(channel, "enabled", Mock(return_value=enabled)), patch(MODULE + "send_reserved") as resend:
                self.assertEqual(channel.recover_delivery(action), observation)
                resend.assert_not_called()

    def test_automatic_sources_require_a_matching_recovery_observation_before_resending(self):
        channel, store, broker = make_channel(self.scratch, automaticSources=True)
        self.addCleanup(channel.close)
        store.state["actions"]["r1"] = action = dict(id="r1", issue=7, stage="development", status="reserved",
                                                   transport="not-sent", epoch=3)
        store.state["tasks"]["7"] = dict(active="r1")
        broker.executor = {"development": Mock()}
        broker.capacity.return_value = (3, [])
        broker.check_iteration = None
        channel.enabled = Mock(return_value=True)
        with patch(MODULE + "reconcile_launch", return_value=action), patch(MODULE + "send_reserved", return_value="sent") as resend, \
                patch(MODULE + "project_binding", return_value="binding"), \
                patch("kit.runtime.director.occupied_issues", return_value=set()), \
                patch("kit.runtime.resume_sources.observe_tasks", return_value={"7": dict(receipt="r1", next="recover-dispatch")}) as observe:
            self.assertEqual(channel.recover_delivery(action), "sent")
            self.assertEqual(observe.call_args.args[:3], (channel.cfg, "binding", store.state))
            self.assertEqual(observe.call_args.kwargs, dict(only=7))
            resend.reset_mock()
            for observation in (dict(receipt="other", next="recover-dispatch"), dict(receipt="r1", next="observe-worker")):
                self.assertEqual(channel.recover_delivery(action, observation=observation), action)
            resend.assert_not_called()
            self.assertEqual(channel.recover_delivery(action, observation=dict(receipt="r1", next="recover-dispatch")), "sent")


class SelectionTests(ChannelCase):
    def binding(self, **project):
        return dict(slug="o/r", root="/root", branch="main", project=project)

    def test_a_manual_selection_recommends_from_the_filtered_queue_without_registering_scope(self):
        channel, store = self.channel, self.store
        with patch(MODULE + "project_binding", return_value=self.binding()):
            store.state["taskIntakePaused"] = True
            self.assertEqual(channel.select([], set(), set(), 3), dict(next="no-eligible-task", reason="new task assignments are paused"))
            store.state["taskIntakePaused"] = False
            self.assertEqual(channel.select([], set(), set(), 3)["reason"], "project has no registered tracker")
        with patch(MODULE + "project_binding", return_value=dict(self.binding(), slug="other")), self.assertRaisesRegex(
                Refused, "belongs to another project"):
            channel.select([], set(), set(), 3)
        binding = self.binding(tracker=dict(statuses=1))
        queue = dict(issues=[dict(issue=1, status="Ready"), dict(issue=2, status="Not Ready")], existing=[dict(issue=1, status="Ready")],
                     finished=[1, 2])
        with patch(MODULE + "project_binding", return_value=binding), patch(MODULE + "selected_iteration", return_value="it"), \
                patch(MODULE + "selection_queue", return_value=queue) as build, \
                patch(MODULE + "recommend", return_value="recommended") as recommend, \
                patch(MODULE + "ready_in_checkout", return_value=True) as ready:
            self.assertEqual(channel.select(("s",), {5}, {6}, 3, eligible={1}, required_status="Ready"), "recommended")
            self.assertEqual(build.call_args.kwargs, dict(streams=("s",), active={6}, include_items=False, tracked=(), selected="it"))
            filtered, claimed, probe = recommend.call_args.args
            self.assertEqual((filtered["issues"], filtered["existing"], filtered["finished"]),
                             ([dict(issue=1, status="Ready")], [dict(issue=1, status="Ready")], []))
            self.assertEqual(claimed, {5})
            self.assertTrue(probe(1))
            ready.assert_called_once_with("/root", 1)

    def test_automatic_registration_enforces_owner_capacity_coverage_and_delegates_adopted_work(self):
        channel, store, broker = make_channel(self.scratch, automaticSources=True)
        self.addCleanup(channel.close)
        channel.enabled = Mock(return_value=True)
        store.state.update(migrationInventory={"4": {}, "5": {}})
        broker.capacity = Mock(return_value=(3, []))
        binding = dict(slug="o/r", root="/r", branch="main", project=dict(tracker=dict(requirementCoverage=True)))
        queue = dict(issues=[], existing=[], finished=[])
        registered = dict(next="dispatch", issue=9, scope="s")
        with patch(MODULE + "project_binding", return_value=binding), patch(MODULE + "selected_iteration", return_value="it"), \
                patch(MODULE + "selection_queue", return_value=queue) as build, \
                patch(MODULE + "register_selected", return_value=registered) as register, \
                patch("kit.runtime.analyst.task_review", return_value="reviewed") as review, \
                patch("kit.runtime.review_repair.rejection_for_assignment", return_value=None):
            self.assertEqual(channel.select([], {4}, set(), 3, origin="start", start_group=True), registered)
            self.assertEqual(build.call_args.kwargs["tracked"], {5})
            options = register.call_args.kwargs
            self.assertEqual((options["origin"], options["capacity"]), ("start", broker.capacity))
            self.assertTrue(options["coverage"] is not None)
            self.assertEqual(options["coverage"](9), "reviewed")
            self.assertEqual(review.call_args.args[2:4], (binding, 9))
            enabled = register.call_args.args[6]
            self.assertTrue(enabled())
            store.state["taskIntakePaused"] = True
            with self.assertRaisesRegex(LaunchHeld, "paused"):
                enabled()
            store.state["taskIntakePaused"] = False
            for name, edit in (("paused", lambda: setattr(channel, "enabled", Mock(return_value=False))),
                               ("owner", lambda: store.state.update(owner=dict(machine="x", terminal="t"))),
                               ("epoch", lambda: store.state.update(epoch=4))):
                edit()
                with self.subTest(name), self.assertRaisesRegex(Refused, "lost its authorized owner"):
                    enabled()
                channel.enabled = Mock(return_value=True)
                store.state.update(owner=dict(OWNER), epoch=3)
            broker.capacity.return_value = (1, ["t"])
            store.state["tasks"] = {"1": dict(stage="plan")}
            with self.assertRaises(CapacityFull):
                enabled()
            # repair and a fully-selected single issue carry their own options
            channel.select([], set(), set(), 3, eligible={7}, required_status="Not Ready")
            self.assertEqual(register.call_args.kwargs["repair_issue"], 7)
            self.assertNotIn("capacity", register.call_args.kwargs)
        with patch(MODULE + "project_binding", return_value=binding), patch(MODULE + "selected_iteration"), \
                patch(MODULE + "selection_queue", return_value=queue), \
                patch.object(channel, "assign_team", return_value=dict(id="r1", terminal="t1", stage="issue-team")) as team:
            assigned = dict(next="dispatched", issue=9, receipt="r1", terminal="t1", stage="issue-team")
            for registered, expected in (
                    (dict(next="resume-existing-pr", issue=9, delivery=dict(missingQa=True)), assigned),
                    (dict(next="resume-existing-pr", issue=9, delivery=dict(qaWithoutExactHead=True)), assigned),
                    (dict(next="resume-existing-pr", issue=9, delivery=dict()), assigned),
                    (dict(next="dispatch", issue=9), dict(next="dispatch", issue=9))):
                with self.subTest(registered=registered), patch(MODULE + "register_selected", return_value=registered):
                    team.reset_mock()
                    self.assertEqual(channel.select([], set(), set(), 3), expected)
                    self.assertEqual(team.call_count, int(registered["next"] == "resume-existing-pr"))

    def test_a_refused_existing_pr_never_keeps_a_free_seat_from_the_next_and_an_empty_seat_is_said_once(self):
        import io
        channel, store, broker = make_channel(self.scratch, automaticSources=True)
        self.addCleanup(channel.close)
        store.state.update(migrationInventory={"13": dict(next="resume-existing-pr", pr=40, slotWait=5)})
        broker.capacity.return_value = (3, set())
        binding = dict(slug="o/r", root=self.scratch, project=dict(tracker=dict(kind="github")))
        queue = dict(issues=[], existing=[], finished=[], iteration="MVP1")
        asked = []
        def register(cfg, db, bound, rows, claimed, *rest, **options):
            asked.append(sorted(claimed))
            waiting = [n for n in (47, 13) if n not in claimed]
            return dict(next="resume-existing-pr", issue=waiting[0]) if waiting else dict(next="no-eligible-task", iteration="MVP1")
        def assign(issue, state):
            if issue == 47:
                raise CapacityFull("project issue cap reached")
            if issue == 13 and not admit:
                raise LaunchHeld("its files are claimed by Task #21")
            return dict(id="r13", terminal="t9", stage="issue-team")
        admit, out = [], io.StringIO()
        with patch(MODULE + "project_binding", return_value=binding), patch(MODULE + "selected_iteration"), \
                patch(MODULE + "selection_queue", return_value=queue), patch(MODULE + "register_selected", side_effect=register), \
                patch.object(channel, "assign_team", side_effect=assign), patch("sys.stderr", out):
            # nobody can be seated: the pass goes on past each refusal and says why the seat stays empty, once
            self.assertEqual(channel.select([], set(), set(), 3)["next"], "no-eligible-task")
            self.assertEqual(asked, [[], [47], [13, 47]])
            channel.select([], set(), set(), 3)
            line = ("Seat free, nobody admitted: #47 project issue cap reached; #13 its files are claimed by Task #21; "
                    "selection answered no-eligible-task")
            self.assertEqual(out.getvalue().count("Seat free"), 1)
            self.assertIn(line, out.getvalue())
            # the next one in line is seated in the same pass that refused the first
            admit.append(True)
            self.assertEqual(channel.select([], set(), set(), 3),
                             dict(next="dispatched", issue=13, receipt="r13", terminal="t9", stage="issue-team"))
            # with every seat taken the refusal stays what it was
            broker.capacity.return_value = (1, {"t1"})
            with self.assertRaises(CapacityFull):
                channel.select([], set(), set(), 3)

    def test_a_split_review_registers_only_the_new_task_before_routing_its_children(self):
        channel, store, broker = make_channel(self.scratch, automaticSources=True)
        self.addCleanup(channel.close)
        channel.enabled = Mock(return_value=True)
        broker.capacity = Mock(return_value=(5, []))
        packet = dict(id="s" * 64, targets=[11, 12])
        binding = dict(slug="o/r", root="/r", branch="main", project={})
        with patch(MODULE + "project_binding", return_value=binding), \
                patch("kit.runtime.scope_split.route_split") as route:
            route.return_value = dict(next="elsewhere")
            self.assertEqual(channel.split_task(packet, OWNER, 3), dict(next="elsewhere"))
            route.assert_called_once_with(channel.cfg, store, binding, OWNER, 3, "s" * 64, [11, 12])
            route.return_value = dict(next="register-split-task", issue=30)
            store.state["taskIntakePaused"] = True
            self.assertEqual(channel.split_task(packet, OWNER, 3)["reason"], "new task assignments are paused")
            store.state["taskIntakePaused"] = False
            channel.cfg["automaticSources"] = False
            self.assertEqual(channel.split_task(packet, OWNER, 3), dict(next="register-scope", issue=30))
            channel.cfg["automaticSources"] = True
            queue = dict(issues=[dict(issue=30), dict(issue=31)], existing=[dict(issue=31)], finished=[30, 31])
            store.state["tasks"] = {"1": {}}
            with patch(MODULE + "selected_iteration", return_value="it"), \
                    patch(MODULE + "selection_queue", return_value=queue) as build, \
                    patch(MODULE + "register_selected", return_value=dict(next="register-scope")) as register:
                held = channel.split_task(packet, OWNER, 3)
                self.assertEqual(held, dict(next="register-scope", sourceReview="s" * 64))
                self.assertEqual(build.call_args.kwargs["tracked"], [30])
                self.assertEqual(queue, dict(issues=[dict(issue=30)], existing=[], finished=[30]))
                self.assertEqual(register.call_args.args[4:6], ({1}, 3))
                enabled = register.call_args.args[6]
                self.assertTrue(enabled())
                for edit in (lambda: store.state.update(owner=dict(machine="x", terminal="t")), lambda: store.state.update(epoch=4)):
                    edit()
                    with self.assertRaisesRegex(Refused, "lost its owning Director"):
                        enabled()
                    store.state.update(owner=dict(OWNER), epoch=3)
                channel.enabled = Mock(return_value=False)
                with self.assertRaises(Refused):
                    enabled()
                register.return_value = dict(next="dispatch")
                route.return_value = dict(next="register-split-task", issue=30)
                route.side_effect = [dict(next="register-split-task", issue=30), dict(next="routed")]
                self.assertEqual(channel.split_task(packet, OWNER, 3), dict(next="routed"))


class NextTaskAndPollTests(ChannelCase):
    def test_a_selection_result_is_reused_only_for_the_same_request_and_unchanged_project_work(self):
        channel, broker = self.channel, self.broker
        broker.capacity = Mock(return_value=(9, []))
        state = dict(epoch=3, tasks={"1": dict(stage="plan")}, landedTasks={"2": 1})
        packet = dict(nonce="n1", streams=["s"])
        self.assertEqual(channel.next_task(packet, dict(state, taskIntakePaused=True))["reason"], "new task assignments are paused")
        done = Mock()
        done.done.return_value = True
        identity = (3, frozenset({1, 2}), frozenset({1}))
        scope = dict(next="dispatch", issue=1, scope="e")
        for name, selection, result, expected in (
                ("same", ("n1", identity, done), scope, scope),
                ("changed", ("n1", (3, frozenset({9}), frozenset()), done), scope, "refresh-selection"),
                ("registered while changed", ("n1", (3, frozenset({9}), frozenset()), done), dict(scope), scope),
                ("imported", ("n1", (3, frozenset({9}), frozenset()), done), dict(next="imported-merge", issue=2), dict(next="imported-merge", issue=2)),
                ("capacity", ("n1", identity, done), CapacityFull("x"), "project issue cap reached"),
                ("measurement", ("n1", identity, done), OSError("x"), Refused),
                ("other nonce", ("n0", identity, done), scope, None)):
            with self.subTest(name):
                state["tasks"]["1"]["scope_evidence"] = "e" if name == "registered while changed" else None
                channel.selection = selection
                if isinstance(result, Exception):
                    done.result.side_effect = result
                else:
                    done.result.side_effect = None
                    done.result.return_value = result
                with patch.object(channel.pool, "submit", return_value="future") as submit:
                    if expected is Refused:
                        with self.assertRaisesRegex(Refused, "measurement unavailable"):
                            channel.next_task(packet, state)
                    else:
                        outcome = channel.next_task(packet, state)
                        if expected == "refresh-selection":
                            self.assertEqual(outcome["next"], "refresh-selection")
                        elif isinstance(expected, str):
                            self.assertEqual(outcome["reason"], expected)
                        elif name == "other nonce":
                            self.assertIsNone(outcome)
                            submit.assert_called_once()
                        else:
                            self.assertEqual(outcome, expected)
        broker.capacity.return_value = (1, [])
        with patch("kit.runtime.broker.occupied_issues", return_value={1}):
            channel.selection = None
            self.assertEqual(channel.next_task(packet, state)["reason"], "project issue cap reached")

    def test_polling_is_rate_limited_and_survives_a_failing_mailbox_or_bootstrap(self):
        channel = self.channel
        mailbox_area = mailbox(channel.cfg, "c" * 64)
        mailbox_area.mkdir()
        with patch(MODULE + "time.monotonic", side_effect=[100, 100.5, 102]), patch(MODULE + "time.time", return_value=5), \
                patch.object(channel, "scheduled_bootstrap", side_effect=[None, Refused("no")]) as bootstrap, \
                patch.object(channel, "process", side_effect=[None, OSError("gone")]) as process, \
                patch("builtins.print") as printed:
            channel.poll()
            channel.poll()
            self.assertEqual((bootstrap.call_count, process.call_count), (1, 1))
            channel.poll()
        self.assertEqual((bootstrap.call_count, process.call_count), (2, 2))
        self.assertEqual(process.call_args.args[0], mailbox_area)
        messages = [call.args[:2] for call in printed.call_args_list]
        self.assertEqual(messages[0], ("Director bootstrap observation pending", "Refused"))
        self.assertEqual((len(messages), messages[1][0]), (2, "Director request pending"))
        self.assertRegex(messages[1][1], r"^OSError at director_channel\.py:\d+ in poll$")


class MountMailboxTests(unittest.TestCase):
    def test_a_local_inference_director_runs_behind_the_provisioned_command_with_the_mailbox_mounted(self):
        with tempfile.TemporaryDirectory() as scratch:
            cfg = dict(project="o/r", machine="m", worktree=scratch, witness=scratch + "/head", workerImage="image",
                       director=dict(localInference={"url": "x"}, harness="claude"))
            receipt = "d" * 64
            with patch("kit.runtime.inference.provision", return_value=["docker", "run", "image", "claude"]) as provision, \
                    patch(MODULE + "export_worker_payload", return_value=Path(scratch) / "kit"), \
                    patch(MODULE + "herdr_guidance"), patch("kit.runtime.instruction_sources.write_grant"):
                command = mount_mailbox(cfg, receipt, ["docker", "run", "image", "claude"])
            self.assertEqual(provision.call_args.args[:4], (mailbox(cfg, receipt), "o/r", receipt, "image"))
            self.assertEqual(provision.call_args.args[4], ["claude"])
            self.assertEqual(provision.call_args.args[5]["role"], "director")
            self.assertEqual(command[:2], ["docker", "run"])
            self.assertEqual(command[-2:], ["image", "claude"])
            self.assertEqual(sum(1 for item in command if item == "--mount"), 5)
            with self.assertRaisesRegex(Refused, "invalid Director launch identity"):
                mount_mailbox(cfg, "short", [])
            comma = dict(cfg, witness=scratch + "/a,b/head")
            (Path(scratch) / "a,b").mkdir()
            with patch(MODULE + "export_worker_payload", return_value=Path(scratch) / "kit"), patch(MODULE + "herdr_guidance"), \
                    patch("kit.runtime.instruction_sources.write_grant"), self.assertRaisesRegex(Refused, "unsupported Director mount path"):
                mount_mailbox(comma, "e" * 64, ["docker", "run", "image"])


if __name__ == "__main__":
    unittest.main()
