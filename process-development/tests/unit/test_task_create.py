import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.task_create import create_task, marked, observed
from kit.runtime.task_links import link_task
from test_effects import MemoryStore


class TaskCreationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = dict(machine="m", witness=tmp.name + "/head")
        self.db = MemoryStore()
        self.db.state["owner"] = dict(machine="m", terminal="t")
        self.binding = dict(slug="r")
        self.enabled = lambda: True
        self.spec = dict(title="one result", body="criteria", milestone="MVP", labels=["tools"], blockers=[])
        self.children = list(range(1, 10))
        self.remote = {}
        self.prepare = Mock(return_value=(123, {}))
        self.send = Mock(side_effect=self.send_to_host)

    def send_to_host(self, binding, parent, fields, body):
        self.remote[body] = 12
        self.children.append(12)

    def measure(self, binding, parent, *, adding):
        return dict(tasks=self.children, otherIteration=[], overLimit=len(set(self.children) | {adding}) > 10)

    def submit(self, **changes):
        return create_task(self.cfg, self.db, self.binding, 90, dict(self.spec, **changes), self.enabled,
                           measure=self.measure, prepare=self.prepare, send=self.send,
                           observe=lambda b,p,r: self.remote.get(marked(self.spec["body"], r["token"])))

    def test_lost_tenth_creation_reply_is_recovered_before_a_link_or_another_creation(self):
        def lost(*args):
            self.send_to_host(*args)
            raise TimeoutError("lost reply")
        self.send.side_effect = lost
        with self.assertRaises(TimeoutError):
            self.submit()
        with self.assertRaisesRegex(Refused, "outstanding Task creation"):
            link_task(self.cfg, self.db, self.binding, 90, 13, self.enabled, measure=self.measure, write=self.fail)
        with self.assertRaisesRegex(Refused, "split Requirement"):
            self.submit(title="different")
        receipt = self.submit()
        self.assertEqual(receipt["number"], 12)
        self.assertEqual(self.submit(), receipt)
        self.assertEqual(self.children, list(range(1, 10)) + [12])
        self.send.assert_called_once()

    def test_a_reserved_creation_github_never_received_is_sent_again_under_its_marker_once_overdue(self):
        self.children = [1]
        now = [1000]
        def submit(**changes):
            return create_task(self.cfg, self.db, self.binding, 90, dict(self.spec, **changes), self.enabled,
                               measure=self.measure, prepare=self.prepare, send=self.send, clock=lambda: now[0],
                               observe=lambda b,p,r: next((n for body,n in self.remote.items()
                                                           if body.startswith(marked("", r["token"]))), None))
        self.send.side_effect = Refused("Task creation needs hosted readback")
        with self.assertRaisesRegex(Refused, "needs hosted readback"):
            submit()
        reserved = dict(self.db.state["pendingTaskCreates"]["90"])
        self.assertEqual((reserved["sentAt"], reserved["sends"]), (1000, 1))
        # inside the wait it only reads back; nothing is sent twice
        self.send.side_effect = self.send_to_host
        now[0] = 1299
        with self.assertRaisesRegex(Refused, "awaits hosted readback"):
            submit()
        self.assertEqual(self.send.call_count, 1)
        # a different request finds the stale reservation overdue, releases it and reserves its own
        now[0] = 1300
        other = submit(title="different")
        self.assertEqual((other["number"], self.send.call_count), (12, 2))
        self.assertNotEqual(other["token"], reserved["token"])
        self.assertFalse(self.db.state["pendingTaskCreates"])
        # the same request is sent again under the marker it reserved
        self.remote.clear()
        self.db.state["pendingTaskCreates"]["90"] = dict(reserved)
        self.db.state["createdTasks"].clear()
        receipt = submit()
        self.assertEqual((receipt["number"], receipt["token"], self.send.call_count), (12, reserved["token"], 3))
        self.assertTrue(self.send.call_args.args[3].startswith(marked("", reserved["token"])))
        self.assertFalse(self.db.state["pendingTaskCreates"])

    def test_creation_refusal_at_ten_leaves_no_issue_or_pending_write(self):
        self.children.append(33)
        with self.assertRaisesRegex(Refused, "split Requirement #90"):
            self.submit()
        self.assertFalse(self.db.state.get("pendingTaskCreates"))
        self.prepare.assert_not_called()
        self.send.assert_not_called()

    def test_current_iteration_refuses_an_independent_outcome_before_issue_creation(self):
        ordinary = self.measure
        self.measure = lambda *a, **kw: dict(ordinary(*a, **kw), currentParentCriteria=["Retain the checkpoint."])
        with self.assertRaisesRegex(Refused, "direct parent criterion"):
            self.submit(title="Export the roster", body="### Outcome\nExport the roster.\n\n### Acceptance criteria\n- [ ] 1. Export the roster.")
        self.send.assert_not_called()
        self.assertFalse(self.db.state.get("pendingTaskCreates"))

    def test_native_placement_rechecks_the_parent_iteration_before_reusing_the_created_task(self):
        ordinary=self.measure
        self.measure=lambda *a,**kw:dict(ordinary(*a,**kw),iteration="later")
        original=self.submit(expectedIteration="later")
        with self.assertRaisesRegex(Refused,"parent iteration changed"):
            self.submit(expectedIteration="different")
        self.assertEqual(self.submit(expectedIteration="later"),original)
        self.send.assert_called_once()

    def test_replay_after_a_human_moves_the_created_task_preserves_the_new_parent(self):
        first = self.submit()
        self.remote.clear()
        self.children.remove(first["number"])
        with self.assertRaisesRegex(Refused, "original Task attachment changed"):
            self.submit()
        self.send.assert_called_once()

    def test_full_native_parent_routes_creation_and_linking_to_one_owner_decision_before_any_write(self):
        self.cfg["project"]="r"
        ordinary=self.measure
        def full(binding,parent,*,adding):
            return dict(ordinary(binding,parent,adding=adding),iteration="current",
                        placementDecision=dict(parent=parent,children=100,limit=100,owner="product-owner"))
        self.measure=full
        with self.assertRaisesRegex(Refused,"Requirement #90 already has 100"):
            self.submit()
        with self.assertRaisesRegex(Refused,"product owner's decision"):
            link_task(self.cfg,self.db,self.binding,90,111,self.enabled,measure=full,write=self.fail)
        question,=self.db.state["questions"].values()
        self.assertEqual((question["issue"],question["state"]),(90,"pending"))
        self.assertFalse(self.db.state.get("pendingTaskLinks"))
        self.assertFalse(self.db.state.get("pendingTaskCreates"))
        self.send.assert_not_called()
        from kit.runtime.alerts import refresh_placement
        key,=self.db.state["questions"]
        resolved=dict(requirement=90,iteration="current",placementDecision=None,otherIteration=[],overLimit=False)
        def refresh(result):
            return refresh_placement(self.cfg,self.db,key,measure=lambda *args,**kw:result,binding=self.binding)
        for changed in (dict(iteration="different"),dict(overLimit=True),dict(otherIteration=[111]),
                        dict(placementDecision=dict(parent=90,children=100))):
            self.assertEqual(refresh(dict(resolved,**changed))["state"],"pending")
        self.assertEqual(refresh(resolved)["state"],"superseded")
        self.assertIn("placementReadback",self.db.state["questions"][key])
        with self.assertRaisesRegex(Refused,"product owner's decision"):
            self.submit()
        self.assertEqual(sorted(row["state"] for row in self.db.state["questions"].values()),["pending","superseded"])
        self.measure=ordinary
        self.assertEqual(self.submit()["number"],12)

    def test_simultaneous_creation_and_reparent_cannot_both_take_the_last_slot(self):
        together = threading.Barrier(2)
        def attempt(action):
            together.wait(timeout=5)
            try:
                action()
                return "added"
            except Refused as error:
                self.assertIn("split", str(error))
                return "refused"
        def attach():
            link_task(self.cfg, self.db, self.binding, 90, 14, self.enabled, measure=self.measure,
                      write=lambda binding,parent,child:self.children.append(child))
        with ThreadPoolExecutor(max_workers=2) as pool:
            runs = [pool.submit(attempt, action) for action in (attach, self.submit)]
            self.assertEqual(sorted(run.result(timeout=15) for run in runs), ["added", "refused"])
        self.assertEqual(len(set(self.children)), 10)

    def test_readback_requires_the_holding_authors_marker_on_the_direct_task(self):
        token = "d" * 48
        row = dict(number=19, type=dict(name="Task"), user=dict(id=123), body=marked("criteria", token))
        rows = [[dict(row, user=dict(id=999)), dict(row, type=dict(name="Question"))], [row]]
        read = Mock(return_value=rows)
        self.assertEqual(observed(dict(slug="o/r"), 18, dict(author=123,token=token), read), 19)
        self.assertIn("--paginate", read.call_args.args[0])
        self.assertIn("/issues/18/sub_issues", read.call_args.args[0][-1])
