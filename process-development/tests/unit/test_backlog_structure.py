"""No Task with an undelivered blocker is under work; every blockedBy edge sits at the level the backlog rules give it."""
import copy
import io
import unittest

from kit.runtime import backlog_structure as bs
from kit.runtime.dispatch import new_state, Refused
from kit.runtime.foresee import apart

from test_ancestor_blockers import Board


def node(kind, parent=None, blockers=()):
    return dict(kind=kind, parent=parent, blockers=sorted(blockers))


def backlog():
    """Features 1 and 2; Requirements 10 and 11 under Feature 1, 20 under Feature 2; Tasks 100, 101 under 10, 110 under 11,
    200 under 20; Task 300 stands under Requirement 20 as well."""
    return {1: node("Feature"), 2: node("Feature"), 10: node("Requirement", 1), 11: node("Requirement", 1),
            20: node("Requirement", 2), 100: node("Task", 10), 101: node("Task", 10), 110: node("Task", 11),
            200: node("Task", 20), 300: node("Task", 20)}


class Store:
    def __init__(self, state):
        self.state, self.writes = state, 0

    def read(self):
        return self.writes, copy.deepcopy(self.state)

    def append(self, tip, state):
        self.state, self.writes = copy.deepcopy(state), self.writes + 1
        return self.writes


def journal(**tasks):
    state = new_state("r")
    state.update(epoch=1, owner=dict(machine="m", terminal="t1"))
    state["tasks"] = {str(k): dict(dict(stage="plan", active=None, criteria=["AC1"]), **v) for k, v in tasks.items()}
    return state


class MeasureTests(unittest.TestCase):
    """What holds a Task is what selection's own readiness test says: ancestor_blockers (its delivered test, debt, modes) and the
    ready-check blocker condition. These tests build that readiness from the real ancestor_blockers.Pass."""

    def ready_from(self, board, mode):
        def ready(root, issue, ancestors=False):
            reason = board.pass_(mode).reason(issue)
            return dict(gaps=[dict(issue=issue, reason=reason, ancestor=True)] if reason else [])
        return ready

    def features(self, delivered):
        board = Board().add(100, "Feature", blocked_by=[101]).add(101, "Feature")
        board.add(200, "Requirement", 100).add(1, "Task", 200).add(201, "Requirement", 101).add(301, "Task", 201)
        if delivered:
            board.merged.add(301)
        return board

    def test_a_feature_whose_only_open_requirement_has_all_its_tasks_merged_holds_nobody(self):
        board = self.features(True)
        state = journal(**{"1": {}})
        for mode in ("planned", "all"):
            self.assertEqual(bs.measure(dict(root="r"), state, ready=self.ready_from(board, mode)), {})
        self.assertEqual(bs.sweep_state(state, {}, 0), (False, []))
        self.assertIn("1", state["tasks"])

    def test_the_converse_a_feature_requirement_with_an_unmerged_task_holds_the_task_under_planned_and_all_but_not_order(self):
        board = self.features(False)
        state = journal(**{"1": {}})
        for mode in ("planned", "all"):
            held = bs.measure(dict(root="r"), state, ready=self.ready_from(board, mode))
            self.assertEqual([n for n, _ in held["1"]], [101])
        self.assertEqual(bs.measure(dict(root="r"), state, ready=self.ready_from(board, "order")), {})
        changed, lines = bs.sweep_state(state, held, 5)
        self.assertEqual((changed, state["tasks"]), (True, {}))
        self.assertEqual(lines, ["Task #1 returned to the backlog: blocked by #101, which is not delivered; it is selected again "
                                 "by itself when #101 is delivered"])

    def test_only_a_blocker_gap_takes_a_task_out_and_a_task_that_cannot_be_measured_stays(self):
        state = journal(**{"1": {}, "2": {}, "3": {}})

        def ready(root, issue, ancestors=False):
            if issue == 3:
                raise Refused("readiness measurement unavailable")
            return dict(gaps=[dict(issue=issue, reason="Condition 2 failed: open Questions")] if issue == 1 else
                        [dict(issue=issue, reason="Condition 5 failed: blockers not merged or in the change the branch starts from: #8, #9.")])
        self.assertEqual(bs.measure(dict(root="r"), state, ready=ready),
                         {"2": [(8, "Condition 5 failed: blockers not merged or in the change the branch starts from: #8, #9.")]})
        self.assertEqual(bs.named("Requirement #200 is blocked by Requirement #201: Tasks #301 not merged"), 201)


class CrossParentTests(unittest.TestCase):
    def test_an_edge_between_tasks_of_two_requirements_is_found_and_levelled(self):
        nodes = backlog()
        nodes[100]["blockers"] = [101, 110, 200]
        self.assertEqual(bs.cross_parent(nodes), [(100, 110), (100, 200)])
        self.assertEqual(bs.level(nodes, 100, 110), (10, 11))
        self.assertEqual(bs.level(nodes, 100, 200), (1, 2))
        self.assertEqual(bs.level(nodes, 100, 101), (100, 101))

    def test_a_requirement_blocked_across_features_is_levelled_to_the_features(self):
        nodes = backlog()
        nodes[10]["blockers"] = [20, 11]
        self.assertEqual(bs.cross_parent(nodes), [(10, 20)])
        self.assertEqual(bs.level(nodes, 10, 20), (1, 2))

    def test_the_edge_is_moved_after_the_new_one_is_written_and_a_refusal_drops_nothing(self):
        nodes, out, calls = backlog(), io.StringIO(), []
        nodes[100]["blockers"] = [110]
        moved = bs.correct({}, nodes, link=lambda a, b: calls.append(("link", a, b)), unlink=lambda a, b: calls.append(("unlink", a, b)), out=out)
        self.assertEqual(moved, [(100, 110, 10, 11)])
        self.assertEqual(calls, [("link", 10, 11), ("unlink", 100, 110)])
        self.assertIn("Backlog fault: #100 is blocked by #110, which has a different parent (#10 vs #11)", out.getvalue())
        self.assertIn("Backlog corrected: block #100<-#110 moved to #10<-#11", out.getvalue())
        calls.clear()

        def refuse(a, b):
            raise Refused("would close a cycle")
        nodes[10]["blockers"], out = [], io.StringIO()
        self.assertEqual(bs.correct({}, nodes, link=refuse, unlink=lambda a, b: calls.append(1), out=out), [])
        self.assertEqual(calls, [])
        self.assertIn("is not moved to #10<-#11: would close a cycle", out.getvalue())

    def test_a_feature_edge_that_would_not_hold_is_not_moved_and_the_task_edge_stays(self):
        nodes, out, calls = backlog(), io.StringIO(), []
        nodes[100]["blockers"] = [200]
        bs.SAID.clear()
        moved = bs.correct({}, nodes, features=False, link=lambda a, b: calls.append(1), unlink=lambda a, b: calls.append(2), out=out)
        self.assertEqual((moved, calls), ([], []))
        self.assertEqual(out.getvalue().count("not moved to Feature #1<-#2 because Feature blocks do not hold Tasks under this "
                                              "project's setting (featureBlockers: order): the owner decides"), 1)
        self.assertEqual(bs.correct({}, nodes, features=False, link=None, unlink=None, out=out), [])
        self.assertEqual(out.getvalue().count("owner decides"), 1)

    def test_a_pair_already_recorded_at_the_level_is_not_written_again(self):
        nodes, calls = backlog(), []
        nodes[100]["blockers"] = [110]
        nodes[10]["blockers"] = [11]
        bs.SAID.clear()
        bs.correct({}, nodes, link=lambda a, b: calls.append("link"), unlink=lambda a, b: calls.append("unlink"), out=io.StringIO())
        self.assertEqual(calls, ["unlink"])


class GraphTests(unittest.TestCase):
    def test_the_open_issues_are_read_in_pages_with_their_open_blockers(self):
        pages = [dict(data=dict(repository=dict(issues=dict(
            pageInfo=dict(hasNextPage=True, endCursor="c1"),
            nodes=[dict(number=843, issueType=dict(name="Task"), parent=dict(number=131),
                        blockedBy=dict(nodes=[dict(number=688, state="OPEN"), dict(number=5, state="CLOSED")]))])))),
            dict(data=dict(repository=dict(issues=dict(pageInfo=dict(hasNextPage=False, endCursor=None),
                 nodes=[dict(number=688, issueType=dict(name="Task"), parent=dict(number=686), blockedBy=dict(nodes=[]))]))))]
        asked = []

        def read(argv):
            asked.append(argv)
            return pages[len(asked) - 1]
        nodes = bs.read_graph(dict(slug="o/r"), read=read)
        self.assertEqual(nodes, {843: node("Task", 131, [688]), 688: node("Task", 686)})
        self.assertNotIn("cursor=c1", asked[0])
        self.assertIn("cursor=c1", asked[1])

    def test_a_page_without_issues_is_refused(self):
        with self.assertRaises(Refused):
            bs.read_graph(dict(slug="o/r"), read=lambda argv: {"data": {}})


def hold(*keys, by=200):
    return {str(k): [(by, "Condition 5 failed: blockers not merged or in the change the branch starts from: #%d." % by)] for k in keys}


class ReturnTests(unittest.TestCase):
    def setUp(self):
        bs.SAID.clear()

    def sweep(self, state, held):
        store, out = Store(state), io.StringIO()
        gone = bs.return_blocked(store, state, lambda: True, held, out=out)
        return store, gone, out.getvalue()

    def test_a_planning_task_that_selections_readiness_refuses_for_a_blocker_goes_back_to_the_backlog(self):
        state = journal(**{"100": {}, "101": {}})
        state["taskRecovery"] = {"100": dict(next="x")}
        state["slotLent"] = {"100": dict(reason="y")}
        store, gone, said = self.sweep(state, hold(100))
        self.assertEqual(gone, ["100"])
        self.assertEqual(sorted(store.state["tasks"]), ["101"])
        self.assertNotIn("100", store.state["taskRecovery"])
        self.assertNotIn("100", store.state["slotLent"])
        self.assertEqual(said.strip(), "Task #100 returned to the backlog: blocked by #200, which is not delivered; it is selected "
                                       "again by itself when #200 is delivered")
        self.assertEqual(self.sweep(store.state, hold(100))[1], [])

    def test_a_task_that_selection_would_start_is_never_returned(self):
        state = journal(**{"100": {}, "101": {}})
        store, gone, said = self.sweep(state, {})
        self.assertEqual((gone, said, sorted(store.state["tasks"])), ([], "", ["100", "101"]))

    def test_a_task_with_a_pull_request_a_delivered_head_or_a_gate_correction_stays_registered(self):
        state = journal(**{"100": dict(publication=dict(pr=7)), "101": dict(prReceipt="r"), "110": dict(artifact="a"),
                           "111": dict(gateCorrection=dict(digest="d"))})
        self.assertEqual(self.sweep(state, hold(100, 101, 110, 111))[1], [])

    def test_a_returned_task_waits_only_for_registered_tasks_and_is_free_the_moment_the_last_is_delivered_or_returned(self):
        from unittest.mock import patch
        state = journal(**{"110": dict(stage="development", started=dict(plan="p")), "200": {}})
        with patch("kit.runtime.seat_chain.waiting", lambda s: {110: {200}}), patch("kit.runtime.seat_chain.edges", lambda s, claims=True: {110: {200}}):
            store, gone, said = self.sweep(state, {})
        self.assertEqual((gone, bs.returned_wait(store.state, 110)), (["110"], [200]))
        self.assertIn("returned to the backlog: blocked by #200", said)
        landed = copy.deepcopy(store.state)
        landed.setdefault("landedTasks", {})["200"] = {}
        self.assertEqual(bs.returned_wait(landed, 110), [])
        unregistered = copy.deepcopy(store.state)
        unregistered["tasks"].pop("200")
        self.assertEqual(bs.returned_wait(unregistered, 110), [])
        self.assertNotIn("110", self.sweep(unregistered, {})[0].state["backlogReturns"])

    def test_two_tasks_that_claim_each_others_files_and_are_both_returned_do_not_hold_each_other(self):
        from unittest.mock import patch
        state = journal(**{"100": dict(stage="development"), "101": dict(stage="development")})
        with patch("kit.runtime.seat_chain.waiting", lambda s: {100: {101}, 101: {100}}):
            store, gone, _ = self.sweep(state, {})
        self.assertEqual(gone, ["100", "101"])
        self.assertEqual((bs.returned_wait(store.state, 100), bs.returned_wait(store.state, 101)), ([], []))

    def test_a_live_lead_is_stood_down_first_and_the_task_goes_on_the_next_pass(self):
        state = journal(**{"100": {}})
        state["issueTeams"] = {"100": "a1"}
        state["actions"]["a1"] = dict(id="a1", issue=100, stage="issue-team", epoch=1, status="launched")
        store, gone, said = self.sweep(state, hold(100))
        self.assertEqual((gone, said), ([], ""))
        self.assertEqual(store.state["actions"]["a1"]["status"], "settled")
        self.assertEqual(self.sweep(store.state, hold(100))[1], ["100"])

    def test_a_task_is_not_returned_for_a_question_it_waits_on_or_a_turn_that_is_out(self):
        state = journal(**{"100": {}})
        state["actions"]["t1"] = dict(id="t1", issue=100, stage="plan", status="launched", epoch=1)
        self.assertEqual(self.sweep(state, hold(100))[1], [])
        state = journal(**{"100": {}})
        state["productQuestions"] = {"q": dict(issue=100, number=9, status="filed")}
        self.assertEqual(self.sweep(state, hold(100))[1], [])

    def test_the_board_goes_back_to_todo_only_when_the_process_had_moved_it(self):
        writes = []
        binding = dict(project=dict(tracker={}))
        self.assertTrue(bs.restore_board(binding, 100, status=lambda b, i: "In Progress", write=lambda *a: writes.append(a[1:3])))
        self.assertFalse(bs.restore_board(binding, 101, status=lambda b, i: "Todo", write=lambda *a: writes.append(a)))
        self.assertEqual(writes, [(100, "Todo")])


class QueueTests(unittest.TestCase):
    def test_blocked_owner_and_process_fix_tasks_are_reported_apart_from_the_queue(self):
        state = journal(**{"843": dict(stage="owner-decision", ownerDecision=dict(waitsOnTasks=[688])),
                           "844": dict(stage="owner-decision", ownerDecision=dict(waitsOn=[5])),
                           "845": dict(stage="owner-decision", ownerDecision=dict(governor=True))})
        rows = [dict(issue=843, place="parked"), dict(issue=844, place="parked"), dict(issue=845, place="parked"),
                dict(issue=846, place="claimant-wait"), dict(issue=847, place="held"), dict(issue=900, place="seated")]
        view, classes = apart(state, rows)
        self.assertEqual([r["issue"] for r in view], [900])
        self.assertEqual({k: [r["issue"] for r in v] for k, v in classes.items()},
                         dict(seated=[900], queue=[], blocked=[843, 846], owner=[844], fix=[845, 847]))
        self.assertEqual(classes["blocked"][0]["blockedBy"], [688])


class SweepTests(unittest.TestCase):
    def test_one_sweep_returns_the_blocked_task_then_moves_the_cross_parent_edge(self):
        from unittest.mock import patch
        bs.SAID.clear()

        def issue(number, kind, parent, blockers=()):
            return dict(number=number, issueType=dict(name=kind), parent=dict(number=parent) if parent else None,
                        blockedBy=dict(nodes=[dict(number=b, state="OPEN") for b in blockers]))
        reads = []

        def read(argv):
            reads.append(1)
            rows = [issue(1, "Feature", None), issue(10, "Requirement", 1), issue(11, "Requirement", 1),
                    issue(100, "Task", 10, [110]), issue(110, "Task", 11)]
            return dict(data=dict(repository=dict(issues=dict(pageInfo=dict(hasNextPage=False, endCursor=None), nodes=rows))))
        state = journal(**{"100": {}})
        state["project"] = "o/r"
        store, calls = Store(state), []
        # the readiness selection runs counts the cross-parent edge as a blocker
        ready = lambda root, number, ancestors=False: dict(gaps=[dict(issue=number, reason="Condition 5 failed: blockers not merged "
                                                                       "or in the change the branch starts from: #110.")])
        holds = bs.Structure(dict(machine="m", worktree="w"), store, lambda: True, read=read, ready=ready,
                             link=lambda a, b: calls.append(("link", a, b)), unlink=lambda a, b: calls.append(("unlink", a, b)))
        with patch("kit.runtime.config.project_binding", lambda root: dict(slug="o/r", root="r", project={})):
            holds.sweep()
        self.assertEqual(calls, [("link", 10, 11), ("unlink", 100, 110)])
        self.assertEqual(len(reads), 1)
        self.assertEqual(store.state["tasks"], {})


if __name__ == "__main__":
    unittest.main()
