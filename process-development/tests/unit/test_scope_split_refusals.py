"""Refusals and guard rails when a stopped aggregate review is split across delivery Tasks."""
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.scope_split import (map_split, open_task_criteria, route_split, split_next, split_prerequisites)
from test_effects import MemoryStore


class SplitInputTests(unittest.TestCase):
    def test_a_recipient_must_be_an_open_task_with_its_own_numbered_criteria(self):
        binding = dict(slug="o/r")
        body = "### Acceptance criteria\n\n- [ ] 1. First result.\n- [ ] 2. Second result.\n"
        row = dict(number=5, state="open", type=dict(name="Task"), body=body)
        read = lambda changes: (lambda args: dict(row, **changes))
        self.assertEqual(open_task_criteria(binding, 5, read=read({})), ["First result.", "Second result."])
        for changes in (dict(number=6), dict(state="closed"), dict(type=None), dict(type=dict(name="Requirement")),
                        dict(body=None)):
            with self.subTest(changes), self.assertRaisesRegex(Refused, "open Task"):
                open_task_criteria(binding, 5, read=read(changes))
        for text in ("No criteria here.", "### Acceptance criteria\n\n- [ ] 2. Only second.\n"):
            with self.subTest(text), self.assertRaisesRegex(Refused, "numbered acceptance criteria"):
                open_task_criteria(binding, 5, read=read(dict(body=text)))

    def test_a_partition_must_be_distinct_complete_and_cover_every_recorded_finding(self):
        criteria = ["One.", "Two."]
        gap = lambda criterion: dict(kind="criterion-gap", criterion=criterion, expected="e", observed="o")
        refusals = (
            (criteria, [], {81: ["One."]}),
            (["One.", "One."], [], {81: ["One."], 82: ["One."]}),
            (criteria, [], {81: [], 82: ["Two."]}),
            (criteria, [], {81: criteria, 82: ["Two."]}),
            (criteria, [], {81: ["One."], 82: ["Other."]}),
            (criteria, [], {81: ["One."], 82: ["One."]}),
            (["One.", "Two.", "Three."], [], {81: ["One."], 82: ["Two."]}),
            (criteria, [dict(receipt="r", references=["r/1", "r/2"], finding=gap("One."))],
             {81: ["One."], 82: ["Two."]}),
            (criteria, [dict(receipt="r", references=["r/1"], finding=gap("Unowned."))],
             {81: ["One."], 82: ["Two."]}),
            (criteria, [dict(receipt="r", references=["r/1"], finding=dict(kind="other"))],
             {81: ["One."], 82: ["Two."]}),
        )
        for criteria_, history, targets in refusals:
            with self.subTest(targets=targets, history=history), self.assertRaises(Refused):
                map_split(criteria_, history, targets)
        extra = dict(kind="extra-step", step="Do more.")
        route = map_split(criteria, [dict(receipt="r", references=["r/1"], finding=extra)],
                          {81: ["One."], 82: ["Two."]})
        self.assertEqual(route["excludedSteps"], {"r/1": "Do more."})

    def test_prerequisites_between_split_tasks_must_form_no_cycle_and_name_a_verified_source(self):
        binding = dict(slug="o/r")
        scopes = {41: ["a"], 42: ["b"]}
        edges = {90: [], 41: [], 42: []}
        rules = {}
        def observe(b, number):
            return dict(issue=number, repository="O/R", relationships=[
                dict(repository="o/r", number=n, state="open", rule=rules.get((number, n), "same-parent-peer"))
                for n in edges[number]])
        prove = Mock(return_value=None)
        split_prerequisites(binding, 90, scopes, observe, prove)
        prove.assert_not_called()
        with self.assertRaisesRegex(Refused, "another Task"):
            split_prerequisites(binding, 90, scopes, lambda b, n: dict(observe(b, n), issue=n + 1), prove)
        with self.assertRaisesRegex(Refused, "another Task"):
            split_prerequisites(binding, 90, scopes, lambda b, n: dict(observe(b, n), repository="x/y"), prove)
        edges[41], edges[42] = [42], [41]
        with self.assertRaisesRegex(Refused, "form a cycle"):
            split_prerequisites(binding, 90, scopes, observe, prove)
        edges.update({41: [90], 42: []})
        with self.assertRaisesRegex(Refused, "cannot wait for its own aggregate #90"):
            split_prerequisites(binding, 90, scopes, observe, prove)
        edges.update({41: [], 42: [41]})
        with self.assertRaisesRegex(Refused, "unverified split prerequisite"):
            split_prerequisites(binding, 90, scopes, observe, prove)
        rules[(42, 41)] = "question"
        result = split_prerequisites(binding, 90, scopes, observe, prove)
        self.assertEqual(result["42"], [dict(repository="o/r", number=41, inherited=False, rule="question",
                                             evidence=None)])


class SplitRoutingRefusalTests(unittest.TestCase):
    def build(self):
        store = MemoryStore()
        owner = dict(machine="host", terminal="t1")
        receipt = "a" * 64
        criteria = ["Produce the inventory.", "Verify migrated compatibility."]
        store.state.update(owner=owner, project="r")
        store.state["actions"][receipt] = dict(issue=2794, finding="f" * 64)
        store.state["stages"]["2794/plan"] = [receipt]
        store.state["tasks"] = {
            "2794": dict(stage="adjudicate-review-scope", criteria=criteria, scope_evidence="proof", active=None,
                         scopeReview=dict(receipt=receipt, stage="plan", acceptedBy=owner)),
            "81": dict(stage="plan", scope_evidence="one", criteria=[criteria[0]]),
            "82": dict(stage="plan", scope_evidence="two", criteria=[criteria[1]])}
        return store, owner, receipt, criteria

    def route(self, store, owner, receipt, criteria, targets=(81, 82), **overrides):
        options = dict(
            size=lambda *_: dict(iteration="MVP1", requirement=7, tasks=[81, 82, 2794], otherIteration=[]),
            dependencies=lambda b, n: dict(repository=b["slug"], issue=n, relationships=[]),
            verify=lambda *_: None, ready=lambda *_: True,
            read_finding=lambda *_: dict(kind="criterion-gap", criterion=criteria[1]))
        options.update(overrides)
        return route_split(dict(machine="host"), store, dict(slug="r", root="fixture"), owner, 1, receipt,
                           list(targets), **options)

    def test_a_split_is_refused_unless_the_accepted_assignment_and_every_recipient_still_match(self):
        store, owner, receipt, criteria = self.build()
        cases = (
            ("name distinct", lambda: None, dict(targets=(81,))),
            ("name distinct", lambda: None, dict(targets=(81, 81))),
            ("name distinct", lambda: None, dict(targets=(81, True))),
            ("accepted Director assignment", lambda: store.state.update(project="other"), {}),
            ("accepted Director assignment", lambda: store.state["tasks"]["2794"]["scopeReview"].pop("acceptedBy"), {}),
            ("accepted Director assignment", lambda: None, dict(targets=(81, 2794))),
            ("not awaiting scope adjudication", lambda: store.state["tasks"]["2794"].update(stage="plan"), {}),
            ("same Requirement and iteration", lambda: None, dict(size=lambda *_: None)),
            ("same Requirement and iteration", lambda: None, dict(size=lambda *_: dict(
                iteration="MVP1", requirement=7, tasks=[81, 2794], otherIteration=[]))),
            ("landed Task cannot receive", lambda: store.state.update(landedTasks={"81": {}}), {}),
            ("original scope registration is missing", lambda: store.state["tasks"]["81"].pop("scope_evidence"), {}),
            ("another aggregate", lambda: store.state["tasks"]["81"].update(stage="await-split-delivery"), {}),
            ("active or decided review", lambda: store.state["tasks"]["82"].update(active="busy"), {}),
        )
        for message, change, overrides in cases:
            store.state = self.build()[0].state
            change()
            args = dict(overrides)
            targets = args.pop("targets", (81, 82))
            with self.subTest(message=message, targets=targets), self.assertRaisesRegex(Refused, message):
                self.route(store, owner, receipt, criteria, targets, **args)
        self.assertNotIn("splitDelivery", store.state["tasks"]["2794"])
        store.state = self.build()[0].state
        self.route(store, owner, receipt, criteria)
        with self.assertRaisesRegex(Refused, "different split already owns"):
            self.route(store, owner, receipt, criteria, (82, 81, 83), size=lambda *_: dict(
                iteration="MVP1", requirement=7, tasks=[81, 82, 83, 2794], otherIteration=[]))
        store.state["tasks"]["82"]["criteria"] = ["Changed."]
        with self.assertRaisesRegex(Refused, "scope changed after assignment"):
            self.route(store, owner, receipt, criteria)

    def test_the_next_split_step_skips_stopped_landed_and_active_recipients(self):
        route = dict(receipt="r", targets=[81, 82, 83])
        state = dict(tasks={"81": dict(reviewStop=dict(stage="plan")), "82": dict(active="w")},
                     splitReviewStops={}, landedTasks={}, actions={}, epoch=1)
        ready = Mock(return_value=True)
        self.assertEqual(split_next(state, route, dict(root="x"), ready),
                         dict(next="register-split-task", issue=83, sourceReview="r", targets=[81, 82, 83]))
        state["tasks"]["81"]["reviewPermit"] = True
        self.assertEqual(split_next(state, route, dict(root="x"), ready)["issue"], 81)
        ready.return_value = False
        state["landedTasks"] = {"83": {}}
        self.assertEqual(split_next(state, route, dict(root="x"), ready)["next"], "follow-split-delivery")
