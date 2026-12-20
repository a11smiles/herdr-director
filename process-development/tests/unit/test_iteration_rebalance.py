"""The one-off rebalance of overfull iterations: its plan, and the writes that carry it out."""
import runtime_loaded  # noqa: F401  (before anything here replaces a runtime name)
import contextlib
import copy
import io
import unittest

from kit.runtime import iteration_rebalance as rebalance
from kit.runtime.broker_cli import _parse
from kit.runtime.dispatch import Refused

FIELD = dict(id="FIELD", __typename="ProjectV2IterationField", configuration=dict(
    iterations=[dict(id="id-" + t, title=t, startDate="2027-0%d-01" % n, duration=14) for n, t in ((3, "C"), (5, "E"))],
    completedIterations=[dict(id="id-" + t, title=t, startDate="2027-0%d-01" % n, duration=14) for n, t in ((1, "A"), (2, "B"), (4, "D"))]))
CAPS = {"iterationRequirementCap": 3, "iterationTaskCap": 100}
BINDING = dict(slug="o/r", project=dict(tracker=dict(doneStatus="Done", iterationField="Iteration")))


def issue(number, kind, iteration, *, status="Todo", state="OPEN", labels=(), parent=None, blockers=(), pull=False):
    return dict(number=number, item="item-%d" % number, kind=kind, state=state, status=status, iteration=iteration,
                labels=set(labels), parent=parent, blockers=list(blockers), pull=pull)


def board(*units, extra=()):
    """The items of a board: each unit is (number, iteration, task count, options)."""
    items = {}
    for number, iteration, tasks, options in units:
        kind = options.pop("kind", "Requirement")
        task_options = options.pop("task", {})
        items[number] = issue(number, kind, iteration, **options)
        for k in range(tasks):
            items[number * 10 + k] = issue(number * 10 + k, "Task", iteration, parent=number, **task_options)
    for row in extra:
        items[row["number"]] = row
    return items


def plan(items, chains=("A,B,C",), caps=None, claimed=()):
    return rebalance.build_plan(items, FIELD, list(chains), caps or CAPS, "Done", set(claimed))


def moves(result, index=0):
    return {move["requirement"]: move["target"] for move in result["chains"][index]["moves"]}


class FakeBoard:
    """The project as the rebalance reads and writes it: reader() is the complete inventory, write() the mutation."""

    def __init__(self, items, fail_after=None, ignore_writes=False):
        self.items, self.writes, self.fail_after, self.ignore = items, [], fail_after, ignore_writes

    def reader(self, binding, read):
        return "PROJECT", copy.deepcopy(self.items), FIELD

    def read(self, args):
        values = dict(word.split("=", 1) for word in args if "=" in word and not word.startswith("query="))
        if self.fail_after is not None and len(self.writes) >= self.fail_after:
            raise Refused("interrupted")
        values.setdefault("iteration", None)
        self.writes.append((values["item"], values["iteration"]))
        if not self.ignore:
            number = int(values["item"].split("-")[1])
            self.items[number]["iteration"] = values["iteration"][3:] if values["iteration"] else None

    def run(self, chains=("A,B,C",), apply=False, caps=None, claimed=()):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            result = rebalance.rebalance(BINDING, list(chains), caps or CAPS, set(claimed), self.read, apply=apply, reader=self.reader)
        return result, log.getvalue()

    def where(self):
        return {number: row["iteration"] for number, row in sorted(self.items.items())}


class PlanTests(unittest.TestCase):
    def test_units_fill_the_first_iteration_then_the_next_and_are_never_spread_evenly(self):
        items = board(*[(n, "A", 1, {}) for n in range(1, 8)])
        result = plan(items)
        self.assertEqual(moves(result), {4: "B", 5: "B", 6: "B", 7: "C"})
        chain = result["chains"][0]
        self.assertEqual((chain["before"], chain["after"]), (dict(A=(7, 7), B=(0, 0), C=(0, 0)), dict(A=(3, 3), B=(3, 3), C=(1, 1))))
        self.assertEqual(rebalance.hops(result), {"A -> B": 3, "A -> C": 1})

    def test_the_task_limit_closes_a_cup_as_well_as_the_requirement_limit(self):
        items = board((1, "A", 4, {}), (2, "A", 4, {}), (3, "A", 4, {}))
        result = plan(items, caps={"iterationRequirementCap": 10, "iterationTaskCap": 9})
        self.assertEqual(moves(result), {3: "B"})
        self.assertEqual(result["chains"][0]["after"]["A"], (2, 8))

    def test_work_that_is_not_debt_goes_first_security_first_within_each_then_by_number(self):
        items = board((1, "A", 1, dict(labels=["debt"])), (2, "A", 1, {}), (3, "A", 1, dict(labels=["debt", "stream:security"])),
                      (4, "A", 1, dict(labels=["stream:security"])), (5, "A", 1, {}))
        result = plan(items, caps={"iterationRequirementCap": 2, "iterationTaskCap": 100})
        self.assertEqual(moves(result), {5: "B", 3: "B", 1: "C"})

    def test_started_units_stay_whatever_the_limits_and_count_first(self):
        items = board((1, "A", 1, dict(status="In Progress")), (2, "A", 2, dict(task=dict(status="Not Ready"))),
                      (3, "A", 1, dict(task=dict(pull=True))), (4, "A", 1, {}), (5, "A", 1, {}), (6, "A", 1, dict(status="Planned")))
        result = plan(items, claimed=[50])
        chain = result["chains"][0]
        self.assertEqual(chain["started"], [1, 2, 3, 5])
        self.assertEqual(moves(result), {4: "B", 6: "B"})
        self.assertEqual(chain["after"]["A"], (4, 5))
        self.assertIn("  A: Requirements 6 -> 4 (limit 3 OVER), Tasks 7 -> 5 (limit 100)", rebalance.lines_of(result))

    def test_a_unit_moves_whole_with_its_open_tasks_and_leaves_closed_work_features_and_questions(self):
        items = board((1, "A", 1, {}), (2, "A", 2, {}), (3, "A", 3, {}), (4, "A", 1, {}), (5, "A", 0, dict(kind="Feature")),
                      extra=[issue(99, "Task", "A", parent=4, state="CLOSED"), issue(98, "Task", "A", parent=4, status="Done"),
                             issue(97, "Question", "A", status="Asked"), issue(96, "Task", "D", parent=4),
                             issue(95, "Requirement", "A", status="Done"), issue(94, "Requirement", "A", state="CLOSED")])
        result = plan(items, caps={"iterationRequirementCap": 3, "iterationTaskCap": 4})
        self.assertEqual(moves(result), {3: "B", 4: "C"})
        moved = {move["requirement"]: move for move in result["chains"][0]["moves"]}
        self.assertEqual(sorted(moved), [3, 4])
        self.assertEqual(moved[3]["tasks"], [30, 31, 32])
        self.assertEqual(moved[4]["tasks"], [40, 96])
        self.assertEqual(moved[4]["writes"], [40, 96, 98, 99, 4])
        self.assertEqual(moved[4]["tasks"], [40, 96])
        for number in (95, 94, 97, 5):
            self.assertNotIn(number, [n for move in moved.values() for n in (move["requirement"], *move["tasks"])])

    def test_a_unit_never_lands_before_the_requirement_it_is_blocked_by(self):
        items = board((1, "A", 1, dict(blockers=[9])), (2, "A", 1, {}), (3, "A", 1, {}), (4, "A", 1, dict(blockers=[1])), (9, "A", 1, {}))
        tight = {"iterationRequirementCap": 2, "iterationTaskCap": 100}
        self.assertEqual(moves(plan(items, caps=tight)), {9: "B", 1: "B", 4: "C"})
        items[1]["blockers"] = []
        self.assertEqual(moves(plan(items, caps=tight)), {3: "B", 4: "B", 9: "C"})
        cycle = board((1, "A", 1, dict(blockers=[2])), (2, "A", 1, dict(blockers=[1])), (3, "A", 1, {}))
        self.assertEqual(moves(plan(cycle, caps={"iterationRequirementCap": 1, "iterationTaskCap": 100})), {1: "B", 2: "C"})

    def test_a_blocker_outside_the_chain_holds_a_unit_at_or_after_its_iteration(self):
        items = board((1, "A", 1, dict(blockers=[50])), (2, "A", 1, dict(blockers=[51])), (3, "A", 1, dict(blockers=[52, 53])),
                      extra=[issue(50, "Requirement", "B"), issue(51, "Requirement", "E"), issue(52, "Requirement", "A", state="CLOSED"),
                             issue(53, "Requirement", None)])
        result = plan(items)
        self.assertEqual(moves(result), {1: "B", 2: "C"})

    def test_what_does_not_fit_the_last_iteration_stays_there_and_is_reported(self):
        items = board(*[(n, "A", 1, {}) for n in range(1, 6)])
        result = plan(items, chains=("A,B",), caps={"iterationRequirementCap": 2, "iterationTaskCap": 100})
        self.assertEqual(moves(result), {3: "B", 4: "B", 5: "B"})
        self.assertEqual(result["chains"][0]["over"], [5])
        text = "\n".join(rebalance.lines_of(result))
        self.assertIn("over the limit: #5 stays in B although it does not fit", text)
        self.assertIn("  B: Requirements 0 -> 3 (limit 2 OVER)", text)

    def test_other_open_work_in_the_chain_counts_against_the_room_and_a_stranded_task_is_left_alone(self):
        items = board((1, "A", 1, {}), (2, "A", 1, {}), (3, "B", 1, {}), (4, "B", 1, {}), (5, "C", 1, {}),
                      extra=[issue(90, "Task", "A", parent=77), issue(91, "Task", "A"), issue(77, "Requirement", "E")])
        tight = {"iterationRequirementCap": 2, "iterationTaskCap": 100}
        result = plan(items, caps=tight)
        self.assertEqual(moves(result), {})
        items.update(board((6, "A", 1, {})))
        self.assertEqual(moves(plan(items, caps=tight)), {6: "C"})
        self.assertEqual([row[0] for row in result["chains"][0]["alone"]], [90, 91])
        self.assertEqual(result["chains"][0]["before"]["A"], (2, 4))

    def test_two_chains_drain_their_own_first_iteration_and_never_share_an_iteration(self):
        items = board(*[(n, "A", 1, {}) for n in range(1, 5)], *[(n, "D", 1, {}) for n in range(11, 15)])
        result = plan(items, chains=("A,B,C", "D,E"), caps={"iterationRequirementCap": 2, "iterationTaskCap": 100})
        self.assertEqual((moves(result, 0), moves(result, 1)), ({3: "B", 4: "B"}, {13: "E", 14: "E"}))
        for bad in (("A,B", "B,C"), ("A",), ("A,Z",), ("C,B",), ("A,A")):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                plan(items, chains=bad if isinstance(bad, tuple) else (bad,))


def tree():
    """Features 1 (none; Requirements 11 in B and 12 in D), 2 (in A; 21 in C with a closed Task in D and Questions in B, E and under
    its Task), 4 (in B; 51 in A) and 5 (no Requirement); Requirement 31 has no iteration but its Task is in A."""
    items = board((11, "B", 1, dict(parent=1)), (12, "D", 0, dict(parent=1)), (21, "C", 1, dict(parent=2)), (31, None, 1, {}),
                  (51, "A", 0, dict(parent=4)), extra=[
        issue(1, "Feature", None), issue(2, "Feature", "A"), issue(4, "Feature", "B"), issue(5, "Feature", None),
        issue(22, "Task", "D", parent=21, state="CLOSED", status="Done"), issue(23, "Question", "B", parent=21, status="Asked"),
        issue(24, "Question", "E", parent=2, status="Asked"), issue(25, "Question", "A", parent=210), issue(26, "Task", "E", parent=99)])
    items[310]["iteration"] = "A"
    return items


class RepairTests(unittest.TestCase):
    def test_every_task_feature_and_question_is_checked_against_its_parent_across_the_board(self):
        result = rebalance.repair_plan(tree(), FIELD)
        got = {(w["kind"], w["number"]): (w["source"], w["target"]) for w in result["parents"]}
        self.assertEqual(got, {("task", 22): ("D", "C"), ("task", 310): ("A", None), ("feature", 1): (None, "D"),
                               ("feature", 2): ("A", "C"), ("feature", 4): ("B", "A"), ("question", 23): ("B", "C"),
                               ("question", 24): ("E", "C"), ("question", 25): ("A", "C")})
        self.assertEqual((result["idle"], result["wrong"]), ([], dict(task=2, feature=3, question=3)))
        self.assertEqual(result["checked"], dict(task=4, feature=3, question=3))

    def test_a_feature_whose_requirements_have_no_iteration_is_left_and_reported(self):
        items = board((51, None, 0, dict(parent=4)), extra=[issue(4, "Feature", "B")])
        result = rebalance.repair_plan(items, FIELD)
        self.assertEqual((result["idle"], result["parents"]), ([4], []))
        self.assertIn("  Features left as they are, their Requirements have no iteration: #4", rebalance.repair_lines(result))

    def test_a_dry_run_changes_nothing_and_apply_is_idempotent_and_resumable(self):
        fake = FakeBoard(tree())
        original = fake.where()
        with contextlib.redirect_stderr(io.StringIO()) as log:
            result = rebalance.repair(BINDING, fake.read, reader=fake.reader)
        self.assertEqual((fake.writes, fake.where(), result["applied"]), ([], original, False))
        self.assertIn("  Feature #1: no iteration -> D", log.getvalue())
        self.assertIn("  Feature #2: A -> C", log.getvalue())
        self.assertIn("Features in their furthest Requirement's iteration: checked 3, wrong 3", log.getvalue())
        broken = FakeBoard(tree(), fail_after=2)
        with self.assertRaises(Refused), contextlib.redirect_stderr(io.StringIO()):
            rebalance.repair(BINDING, broken.read, apply=True, reader=broken.reader)
        broken.fail_after = None
        with contextlib.redirect_stderr(io.StringIO()):
            rebalance.repair(BINDING, broken.read, apply=True, reader=broken.reader)
            whole = FakeBoard(tree())
            rebalance.repair(BINDING, whole.read, apply=True, reader=whole.reader)
            again = rebalance.repair(BINDING, whole.read, apply=True, reader=whole.reader)
        self.assertEqual(broken.where(), whole.where())
        self.assertEqual(again["written"], 0)
        self.assertEqual((whole.where()[22], whole.where()[310], whole.where()[1], whole.where()[24]), ("C", None, "D", "C"))


class ParentTests(unittest.TestCase):
    CAPS = {"iterationRequirementCap": 2, "iterationTaskCap": 100}

    def moving(self):
        items = board(*[(n, "A", 1, dict(parent=101 if n < 4 else 102)) for n in range(1, 6)],
                      extra=[issue(101, "Feature", "A"), issue(102, "Feature", "A"), issue(103, "Feature", "C"),
                             issue(60, "Task", "D", parent=5, state="CLOSED", status="Done"), issue(61, "Question", "A", parent=102),
                             issue(62, "Question", "A", parent=50), issue(63, "Question", "E", parent=103)])
        items[6] = issue(6, "Requirement", "C", parent=103)
        return items

    def test_the_features_questions_and_closed_tasks_of_a_moved_unit_follow_it(self):
        result = plan(self.moving(), caps=self.CAPS)
        self.assertEqual(moves(result), {3: "B", 4: "B", 5: "C"})
        moved = {move["requirement"]: move for move in result["chains"][0]["moves"]}
        self.assertEqual((moved[5]["writes"], moved[5]["tasks"]), ([50, 60, 5], [50]))
        got = {(w["kind"], w["number"]): (w["source"], w["target"]) for w in result["parents"]}
        self.assertEqual(got, {("feature", 101): ("A", "B"), ("feature", 102): ("A", "C"), ("question", 61): ("A", "C"), ("question", 62): ("A", "C")})
        self.assertEqual(result["outside"], {"question": 1})

    def test_a_unit_placed_before_a_requirement_of_a_blocking_feature_is_only_reported(self):
        items = self.moving()
        self.assertEqual(plan(items, caps=self.CAPS)["blocked_earlier"], dict(count=0, examples=[]))
        items[101]["blockers"] = [103]
        result = plan(items, caps=self.CAPS)
        self.assertEqual(moves(result), {3: "B", 4: "B", 5: "C"})
        self.assertEqual(result["blocked_earlier"], dict(count=1, examples=["#3 (Feature #101, B) is earlier than #6 (Feature #103, C)"]))
        self.assertIn("(reported only): 1", "\n".join(rebalance.lines_of(result)))

    def test_apply_writes_the_moves_then_the_parents_and_a_second_apply_writes_nothing(self):
        fake = FakeBoard(self.moving())
        result, log = fake.run(apply=True, caps=self.CAPS)
        where = fake.where()
        self.assertEqual((where[5], where[50], where[60], where[102], where[61], where[62]), ("C",) * 6)
        self.assertEqual((where[101], where[63]), ("B", "E"))
        written = [int(item.split("-")[1]) for item, _ in fake.writes]
        self.assertLess(written.index(5), written.index(102))
        self.assertLess(written.index(102), written.index(61))
        again, _ = fake.run(apply=True, caps=self.CAPS)
        self.assertEqual(again["written"], 0)
        self.assertIn("Feature #102: A -> C", log)


class ApplyTests(unittest.TestCase):
    def crowded(self):
        units = [(n, "A", 2, dict(labels=["debt"] if n % 3 == 0 else [])) for n in range(1, 11)]
        units[1][3]["status"] = "In Progress"
        return board(*units, extra=[issue(88, "Task", "E", parent=7), issue(87, "Requirement", "B")])

    def test_a_dry_run_prints_the_plan_and_writes_nothing(self):
        fake = FakeBoard(self.crowded())
        before = fake.where()
        result, log = fake.run()
        self.assertEqual((fake.writes, fake.where(), result["written"], result["applied"]), ([], before, 0, False))
        self.assertIn("dry run: nothing was changed", log)
        self.assertIn("Units moved: A -> B 2, A -> C 5", log)
        self.assertIn("move #5 (Requirement, 2 open Tasks, 2 in all): A -> B", log)

    def test_apply_moves_each_unit_whole_writes_tasks_before_the_requirement_and_verifies_by_reading_back(self):
        fake = FakeBoard(self.crowded())
        result, log = fake.run(apply=True)
        for move in result["plan"]["chains"][0]["moves"]:
            self.assertEqual({fake.where()[n] for n in (move["requirement"], *move["tasks"])}, {move["target"]})
        self.assertEqual(len(fake.writes), 22)
        self.assertIn("applied: 22 writes, read back and verified", log)
        written = [int(item.split("-")[1]) for item, _ in fake.writes]
        self.assertEqual(written[:3], [50, 51, 5])
        self.assertEqual(written[written.index(7) - 3:written.index(7) + 1], [70, 71, 88, 7])
        again, _ = fake.run(apply=True)
        self.assertEqual((again["written"], again["plan"]["chains"][0]["moves"]), (0, []))

    def test_an_interrupted_apply_resumes_to_the_same_final_state_as_one_that_ran_through(self):
        whole = FakeBoard(self.crowded())
        whole.run(apply=True)
        for stop in (1, 4, 10):
            with self.subTest(stop=stop):
                broken = FakeBoard(self.crowded(), fail_after=stop)
                with self.assertRaises(Refused):
                    broken.run(apply=True)
                self.assertEqual(len(broken.writes), stop)
                broken.fail_after = None
                broken.run(apply=True)
                self.assertEqual(broken.where(), whole.where())

    def test_a_read_that_cannot_be_completed_refuses_before_any_write_and_a_write_that_did_not_hold_is_caught(self):
        fake = FakeBoard(self.crowded())
        def partial(binding, read):
            raise Refused("Project inventory is incomplete")
        with self.assertRaisesRegex(Refused, "incomplete"), contextlib.redirect_stderr(io.StringIO()):
            rebalance.rebalance(BINDING, ["A,B,C"], CAPS, set(), fake.read, apply=True, reader=partial)
        self.assertEqual(fake.writes, [])
        lost = FakeBoard(self.crowded(), ignore_writes=True)
        with self.assertRaisesRegex(Refused, "read-back differs from the plan"):
            lost.run(apply=True)

    def test_the_command_takes_chains_and_an_apply_flag_only_for_this_operation(self):
        _, args = _parse(["rebalance-iterations", "--chain", "A,B", "--chain", "C,D", "--apply", "--config", "x.json"])
        self.assertEqual((args.chain, args.apply), (["A,B", "C,D"], True))
        _, args = _parse(["rebalance-iterations", "--chain", "A,B", "--config", "x.json"])
        self.assertFalse(args.apply)
        _, args = _parse(["rebalance-iterations", "--repair", "--apply", "--config", "x.json"])
        self.assertEqual((args.repair, args.apply, args.chain), (True, True, []))
        for argv in (["rebalance-iterations", "--repair", "--chain", "A,B", "--config", "x"],
                     ["rebalance-iterations", "--repair", "--task-cap", "3", "--config", "x"], ["state", "--repair", "--config", "x"],
                     ["rebalance-iterations", "--config", "x"], ["state", "--chain", "A,B", "--config", "x"],
                     ["state", "--apply", "--config", "x"], ["rebalance-iterations", "--chain", "A,B", "--task-cap", "0", "--config", "x"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                _parse(argv)

    def test_the_inventory_reads_labels_blockers_parents_and_pull_requests_and_refuses_a_partial_relation(self):
        def node(number, kind, **extra):
            content = dict(__typename="Issue", number=number, state="OPEN", repository=dict(nameWithOwner="o/r"), issueType=dict(name=kind),
                           labels=dict(totalCount=1, nodes=[dict(name="debt")]), parent=None,
                           blockedBy=dict(totalCount=2, nodes=[dict(number=9, repository=dict(nameWithOwner="o/r")),
                                                                dict(number=8, repository=dict(nameWithOwner="x/y"))]),
                           closedByPullRequestsReferences=dict(totalCount=1, nodes=[dict(state="OPEN")]))
            content.update(extra)
            return dict(id="item-%d" % number, isArchived=False, content=content, status=dict(name="Todo"),
                        iteration=dict(iterationId="id-A", title="A"))
        rows = [node(1, "Requirement"), node(2, "Task", parent=dict(number=1, repository=dict(nameWithOwner="o/r")))]
        def read(args):
            if args[0] == "project":
                return dict(id="P")
            return dict(data=dict(node=dict(id="P", iterationField=dict(FIELD), items=dict(
                totalCount=len(rows), pageInfo=dict(hasNextPage=False, endCursor=None), nodes=rows))))
        binding = dict(BINDING, project=dict(tracker=dict(kind="github-project", number=2, owner="o", statusField="Status", doneStatus="Done")))
        project, items, field = rebalance.snapshot(binding, read)
        self.assertEqual((project, field["id"]), ("P", "FIELD"))
        self.assertEqual((items[1]["labels"], items[1]["blockers"], items[1]["pull"], items[2]["parent"]), ({"debt"}, [9], True, 1))
        rows[0]["content"]["labels"] = dict(totalCount=3, nodes=[dict(name="debt")])
        with self.assertRaisesRegex(Refused, "incomplete relation inventory"):
            rebalance.snapshot(binding, read)

    def test_the_journal_claims_a_seat_for_a_registered_unfinished_task_or_an_unsettled_action(self):
        state = dict(tasks={"12": dict(slotEpoch=1, stage="development"), "13": dict(slotEpoch=1, stage="complete"), "14": dict(stage="development")},
                     actions={"a": dict(issue=15, status="reserved"), "b": dict(issue=16, status="settled")})
        self.assertEqual(rebalance.claimed_issues(state), {12, 15})
