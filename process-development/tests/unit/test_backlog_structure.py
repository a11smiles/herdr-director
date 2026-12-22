"""No Task with an undelivered blocker is under work; every blockedBy edge sits at the level the backlog rules give it."""
import copy
import io
import unittest

from kit.runtime import backlog_structure as bs
from kit.runtime.dispatch import new_state, Refused
from kit.runtime.foresee import apart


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


class HeldTests(unittest.TestCase):
    def test_an_issue_is_held_by_its_own_blocker_and_by_the_blockers_of_its_parents(self):
        nodes = backlog()
        nodes[100]["blockers"] = [101]
        nodes[10]["blockers"] = [11]
        nodes[1]["blockers"] = [2]
        self.assertEqual(bs.held_by(nodes, 100), {101: 100, 11: 10, 2: 1})
        self.assertEqual(bs.held_by(nodes, 200), {})
        self.assertEqual(bs.held_by(nodes, 101), {11: 10, 2: 1})

    def test_a_feature_edge_holds_only_when_the_project_lets_features_hold(self):
        nodes = backlog()
        nodes[1]["blockers"] = [2]
        self.assertEqual(bs.held_by(nodes, 100), {2: 1})
        self.assertEqual(bs.held_by(nodes, 100, features=False), {})

    def test_under_planned_a_feature_edge_holds_only_while_the_blocker_has_a_requirement_that_is_not_debt(self):
        nodes = backlog()
        nodes[1]["blockers"] = [2]
        self.assertEqual(bs.held_by(nodes, 100, "planned"), {2: 1})
        nodes[20]["labels"] = ["debt"]
        self.assertEqual(bs.held_by(nodes, 100, "planned"), {})

    def test_a_blocker_that_is_itself_blocked_is_named_with_what_it_waits_on(self):
        nodes = backlog()
        nodes[110]["blockers"] = [101]
        nodes[101]["blockers"] = [100]
        self.assertEqual(bs.chain(nodes, 101), [100])
        self.assertEqual(bs.chain(nodes, 110), [101, 100])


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
        self.assertEqual(nodes, {843: dict(node("Task", 131, [688]), labels=[]), 688: dict(node("Task", 686), labels=[])})
        self.assertNotIn("cursor=c1", asked[0])
        self.assertIn("cursor=c1", asked[1])

    def test_a_page_without_issues_is_refused(self):
        with self.assertRaises(Refused):
            bs.read_graph(dict(slug="o/r"), read=lambda argv: {"data": {}})


class ReturnTests(unittest.TestCase):
    def setUp(self):
        bs.SAID.clear()

    def sweep(self, state, nodes):
        store, out = Store(state), io.StringIO()
        gone = bs.return_blocked(store, state, lambda: True, nodes, out=out)
        return store, gone, out.getvalue()

    def test_a_planning_task_with_an_undelivered_blocker_nobody_works_on_goes_back_to_the_backlog(self):
        nodes = backlog()
        nodes[100]["blockers"] = [200]
        state = journal(**{"100": {}, "101": {}})
        state["taskRecovery"] = {"100": dict(next="x")}
        state["slotLent"] = {"100": dict(reason="y")}
        store, gone, said = self.sweep(state, nodes)
        self.assertEqual(gone, ["100"])
        self.assertEqual(sorted(store.state["tasks"]), ["101"])
        self.assertNotIn("100", store.state["taskRecovery"])
        self.assertNotIn("100", store.state["slotLent"])
        self.assertEqual(said.strip(), "Task #100 returned to the backlog: blocked by #200, which is not delivered; it is selected "
                                       "again by itself when #200 is delivered")
        self.assertEqual(self.sweep(store.state, nodes)[1], [])

    def test_a_block_held_by_the_parent_holds_every_child(self):
        nodes = backlog()
        nodes[10]["blockers"] = [20]
        store, gone, _ = self.sweep(journal(**{"100": {}, "101": {}, "110": {}}), nodes)
        self.assertEqual(gone, ["100", "101"])
        self.assertEqual(sorted(store.state["tasks"]), ["110"])
        nodes[1]["blockers"] = [2]
        self.assertEqual(self.sweep(store.state, nodes)[1], ["110"])

    def test_a_task_with_a_pull_request_a_delivered_head_or_a_gate_correction_stays_registered(self):
        nodes = backlog()
        for number in (100, 101, 110):
            nodes[number]["blockers"] = [200]
        state = journal(**{"100": dict(publication=dict(pr=7)), "101": dict(prReceipt="r"), "110": dict(artifact="a")})
        self.assertEqual(self.sweep(state, nodes)[1], [])
        state = journal(**{"100": dict(gateCorrection=dict(digest="d"))})
        self.assertEqual(self.sweep(state, nodes)[1], [])

    def test_a_task_goes_back_whoever_works_on_its_blocker_and_is_not_started_while_a_claimant_is_registered(self):
        from unittest.mock import patch
        nodes = backlog()
        nodes[110]["blockers"] = [20]
        state = journal(**{"110": dict(stage="development", started=dict(plan="p")), "200": {}})
        store, gone, said = self.sweep(state, nodes)
        self.assertEqual(gone, ["110"])
        self.assertEqual(bs.returned_wait(store.state, 110), [])
        state = journal(**{"110": dict(stage="development"), "200": {}})
        with patch("kit.runtime.seat_chain.waiting", lambda s: {110: {200}}):
            store, gone, said = self.sweep(state, nodes)
        self.assertEqual((gone, bs.returned_wait(store.state, 110)), (["110"], [200]))
        self.assertIn("returned to the backlog: blocked by #20", said)
        store.state.setdefault("landedTasks", {})["200"] = {}
        self.assertEqual(bs.returned_wait(store.state, 110), [])
        later = self.sweep(store.state, nodes)[0]
        self.assertNotIn("110", later.state["backlogReturns"])

    def test_a_live_lead_is_stood_down_first_and_the_task_goes_on_the_next_pass(self):
        nodes = backlog()
        nodes[100]["blockers"] = [200]
        state = journal(**{"100": {}})
        state["issueTeams"] = {"100": "a1"}
        state["actions"]["a1"] = dict(id="a1", issue=100, stage="issue-team", epoch=1, status="launched")
        store, gone, said = self.sweep(state, nodes)
        self.assertEqual((gone, said), ([], ""))
        self.assertEqual(store.state["actions"]["a1"]["status"], "settled")
        self.assertEqual(self.sweep(store.state, nodes)[1], ["100"])

    def test_a_task_is_not_returned_for_a_question_it_waits_on_or_a_turn_that_is_out(self):
        nodes = backlog()
        nodes[100]["blockers"] = [200]
        state = journal(**{"100": {}})
        state["actions"]["t1"] = dict(id="t1", issue=100, stage="plan", status="launched", epoch=1)
        self.assertEqual(self.sweep(state, nodes)[1], [])
        state = journal(**{"100": {}})
        state["productQuestions"] = {"q": dict(issue=100, number=9, status="filed")}
        self.assertEqual(self.sweep(state, nodes)[1], [])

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
        edges = {"b": [dict(number=110, state="OPEN")]}

        def issue(number, kind, parent, blockers=()):
            return dict(number=number, issueType=dict(name=kind), parent=dict(number=parent) if parent else None,
                        blockedBy=dict(nodes=[dict(number=b, state="OPEN") for b in blockers]))
        reads = []

        def read(argv):
            reads.append(1)
            moved = len(reads) > 1
            rows = [issue(1, "Feature", None), issue(10, "Requirement", 1, [11] if moved else []), issue(11, "Requirement", 1),
                    issue(100, "Task", 10, [] if moved else [110]), issue(110, "Task", 11)]
            return dict(data=dict(repository=dict(issues=dict(pageInfo=dict(hasNextPage=False, endCursor=None), nodes=rows))))
        state = journal(**{"100": {}})
        state["project"] = "o/r"
        store, calls = Store(state), []
        holds = bs.Structure(dict(machine="m", worktree="w"), store, lambda: True, read=read,
                             link=lambda a, b: calls.append(("link", a, b)), unlink=lambda a, b: calls.append(("unlink", a, b)))
        with patch("kit.runtime.config.project_binding", lambda root: dict(slug="o/r", project={})):
            holds.sweep()
        self.assertEqual(calls, [("link", 10, 11), ("unlink", 100, 110)])
        self.assertEqual(len(reads), 1)
        self.assertEqual(store.state["tasks"], {})


if __name__ == "__main__":
    unittest.main()
