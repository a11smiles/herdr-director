"""Guard rails around amending a Task's written scope from a verified prior-work assessment."""
import copy
import unittest.mock
from contextlib import contextmanager
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from kit.runtime.authority import canonical
from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.journal import Conflict
from test_effects import MemoryStore
from kit.runtime.requirement_context import native
from kit.runtime import scope_reconciliation as module
from kit.runtime.scope_reconciliation import (contribution_owners, narrow_body, pending_scope, reconcile_task,
                                              write_text)
import test_scope_reconciliation as base


def pull(number=5, state="OPEN", nodes=(), **changes):
    row = dict(number=number, state=state, headRefOid="h" * 40, mergeCommit=dict(oid="m" * 40),
               closingIssuesReferences=dict(totalCount=len(nodes), nodes=list(nodes),
                                            pageInfo=dict(hasNextPage=False, endCursor=None)))
    return dict(data=dict(repository=dict(nameWithOwner="O/R", pullRequest=dict(row, **changes))))


def issue(number, repository="o/r", kind="Task", node=None):
    return dict(id=node or f"id{number}", number=number, repository=dict(nameWithOwner=repository),
                issueType=dict(name=kind))


class ContributionOwnerTests(unittest.TestCase):
    def test_only_native_tasks_of_this_repository_own_a_contribution_that_still_matches(self):
        binding = dict(slug="o/r")
        nodes = [issue(9), issue(3), issue(4, kind="Requirement"), issue(5, repository="x/y")]
        self.assertEqual(contribution_owners(binding, 5, "h" * 40, lambda args: pull(nodes=nodes)), [3, 9])
        self.assertEqual(contribution_owners(binding, 5, "m" * 40, lambda args: pull(state="MERGED", nodes=nodes),
                                             merged=True), [3, 9])
        changed = (pull(nodes=nodes, number=6), pull(nodes=nodes, state="CLOSED"), pull(nodes=nodes, headRefOid="z"),
                   dict(pull(nodes=nodes), errors=[1]), dict(data=dict(repository=None)), {})
        for response in changed:
            with self.subTest(response), self.assertRaisesRegex(Refused, "ownership changed"):
                contribution_owners(binding, 5, "h" * 40, lambda args, r=response: r)
        with self.assertRaisesRegex(Refused, "ownership changed"):
            contribution_owners(binding, 5, "m" * 40, lambda args: pull(nodes=nodes), merged=True)


class NarrowBodyTests(unittest.TestCase):
    def setUp(self):
        self.body = "### Acceptance criteria\n\n- [ ] 1. Add 3.\n- [ ] 2. Add 4.\n"
        self.packet = dict(repository="o/r", revision="a" * 40, criteria=[dict(number=1, text="Add 3."),
                                                                           dict(number=2, text="Add 4.")])
        row = dict(status="delivered", remaining=None, reason="Done.", implementation=[dict(path="a b.py")],
                   verification=[], inFlight=[])
        self.report = dict(criteria=[dict(row, criterion=1, text="Add 3."),
                                     dict(row, criterion=2, text="Add 4.", status="partial", remaining="Check four.")])

    def narrow(self, body=None, edits=None, packet=None):
        report = copy.deepcopy(self.report)
        for index, changes in (edits or {}).items():
            report["criteria"][index].update(changes)
        return narrow_body(self.body if body is None else body, packet or self.packet, report, "r" * 64)

    def test_scope_is_narrowed_only_from_unticked_covered_and_verified_criteria(self):
        after = self.narrow()
        self.assertIn("- [ ] 1. Check four.", after)
        self.assertIn("https://github.com/o/r/blob/" + "a" * 40 + "/a%20b.py", after)
        self.assertIn("<!-- process-prior-work:" + "r" * 64 + " -->", after)
        self.assertEqual(native("criteria.py")["parse"](after), [dict(number=1, text="Check four.", ticked=False)])
        crlf = self.narrow(body=self.body.replace("\n", "\r\n"))
        self.assertIn("\r\n### Previous acceptance criteria\r\n", crlf)
        ledgered = self.narrow(body=self.body + '\n<!-- criteria-ledger {"_numbers": [1, 2]} -->\n')
        self.assertIn('"_numbers": [1]', ledgered)
        marked = self.body + "<!-- process-prior-work:" + "r" * 64 + " -->\n"
        refusals = (
            ("criteria changed", dict(body="intro\n" + self.body + "### Acceptance criteria\n")),
            ("criteria changed", dict(body=self.body.replace("Add 4.", "Other."))),
            ("criteria changed", dict(body=self.body + "* loose bullet\n")),
            ("QA evidence", dict(body=self.body.replace("[ ]", "[x]", 1))),
            ("QA evidence", dict(body=self.body + '<!-- criteria-ledger {"1": {"by": "q"}} -->\n')),
            ("does not cover", dict(edits={1: dict(criterion=3)})),
            ("does not cover", dict(edits={1: dict(criterion=1)})),
            ("recorded ownership", dict(edits={1: dict(status="unresolved")})),
            ("recorded ownership", dict(edits={1: dict(inFlight=[1])})),
            ("recorded ownership", dict(edits={1: dict(status="delivered")})),
            ("recorded ownership", dict(edits={0: dict(status="unresolved"), 1: dict(status="unresolved")})),
            ("differs from the current", dict(edits={0: dict(text="Changed.")})),
            ("one observable", dict(edits={1: dict(remaining="two\nlines")})),
            ("one observable", dict(edits={1: dict(remaining=" ")})),
            ("one observable", dict(edits={1: dict(remaining=None)})),
            ("verified source evidence", dict(edits={1: dict(implementation=[])})),
            ("already contains this reconciliation", dict(body=marked.replace("###", "###", 1))),
        )
        for message, kwargs in refusals:
            with self.subTest(message=message, kwargs=kwargs), self.assertRaisesRegex(Refused, message):
                self.narrow(**kwargs)


class WriteTextTests(unittest.TestCase):
    def test_the_registered_writer_runs_from_a_fresh_default_branch_checkout_and_failures_need_readback(self):
        @contextmanager
        def checkout(binding):
            yield dict(root="/checkout")
        fence = Mock()
        with patch.object(module, "review_checkout", checkout), patch.object(module, "git", return_value="head"), \
                patch.object(module, "registered_program", return_value="/bin/writer") as program, \
                patch.object(module.subprocess, "run") as run:
            write_text(dict(), "body", 7, "new body", "head", fence)
            args = run.call_args.args[0]
            self.assertEqual((args[:3], Path(args[3]).name), (["/bin/writer", "body", "7"], "body.md"))
            self.assertEqual(run.call_args.kwargs["cwd"], Path("/checkout"))
            fence.assert_called_once()
            program.assert_called_once_with(dict(root="/checkout"), "editIssue")
            with self.assertRaisesRegex(Refused, "default branch moved"):
                write_text(dict(), "body", 7, "new body", "other", fence)
            run.side_effect = subprocess.CalledProcessError(1, "writer")
            with self.assertRaisesRegex(Refused, "needs native readback"):
                write_text(dict(), "body", 7, "new body", "head", fence)
        self.assertIsNone(pending_scope(dict(), 7))
        state = dict(scopeReconciliations=dict(a=dict(task=7, status="published"), b=dict(task=7, status="pending")))
        self.assertEqual(pending_scope(state, 7), "b")
        self.assertIsNone(pending_scope(state, 8))


class ReconcileRefusalTests(unittest.TestCase):
    """Reuses the fixture of the published-scope tests without collecting their cases twice."""
    setUp = base.ScopeReconciliationTests.setUp
    reconcile = base.ScopeReconciliationTests.reconcile

    def test_an_amendment_is_refused_for_a_stale_assessment_task_or_a_changed_body_at_every_fence(self):
        action = self.store.state["actions"][self.receipt]
        for change, message in ((dict(issue=4), "settled signed prior-work"), (dict(stage="other"), "settled signed"),
                                (dict(disposition="rejected"), "settled signed"), (dict(status="reserved"), "settled signed"),
                                (dict(assessment=None), "settled signed")):
            with self.subTest(change), patch.dict(action, change), self.assertRaisesRegex(Refused, message):
                self.reconcile()
        self.store.state["stages"]["3/prior-work-review"] = ["e" * 64, self.receipt]
        self.reconcile()
        self.store.state["stages"]["3/prior-work-review"] = [self.receipt, "e" * 64]
        self.store.state["scopeReconciliations"].pop(self.receipt)
        self.body = self.original
        with self.assertRaisesRegex(Refused, "different assessment"):
            self.reconcile()
        self.store.state["stages"]["3/prior-work-review"] = [self.receipt]
        reads = dict(number=4, state="open", type=dict(name="Task"), body="")
        with self.assertRaisesRegex(Refused, "current open native issue"):
            reconcile_task(self.cfg, self.store, self.binding, 3, self.receipt, lambda: True,
                           read=lambda _: reads, write=Mock(), observe=lambda _: self.packet)
        def prepared(write, observe=None):
            return self.reconcile(write=write, observe=observe)
        def drifted(binding, n, body, head, fence):
            self.body = self.body + "drift"
            fence()
        with self.assertRaisesRegex(Refused, "ownership or Task body changed before publication"):
            prepared(drifted)
        self.body = self.original
        record = self.store.state["scopeReconciliations"][self.receipt]
        self.assertEqual(record["status"], "pending")
        self.body = self.original + "edited meanwhile"
        with self.assertRaisesRegex(Refused, "body changed after the amendment was prepared"):
            self.reconcile()
        self.body = self.original
        digests = iter([self.packet["digest"], "x" * 64])
        with self.assertRaisesRegex(Refused, "changed at publication"):
            prepared(lambda binding, n, body, head, fence: fence(), lambda p: dict(p, digest=next(digests)))
        with self.assertRaisesRegex(Refused, "awaits exact native readback"):
            prepared(lambda *args: None)


class RacingStore(MemoryStore):
    def __init__(self, losses):
        super().__init__()
        self.losses = losses

    def append(self, base, state):
        if self.losses:
            self.losses -= 1
            raise Conflict()
        return super().append(base, state)


class ReconcileDefaultsTests(unittest.TestCase):
    setUp = base.ScopeReconciliationTests.setUp
    reconcile = base.ScopeReconciliationTests.reconcile

    def test_the_default_observation_reads_the_iteration_and_lost_races_are_retried_or_reconciled(self):
        scope = dict(items=[dict(issue=3, parent=2, status="Todo")], tasks=[3])
        task = dict(digest=self.packet["digest"], linkedPulls=[])
        with patch("kit.runtime.preparation.iteration_scope", return_value=scope) as observed_scope, \
                patch("kit.runtime.preparation.preparation_task", return_value=task) as observed_task:
            self.store.state.pop("scopeReconciliations", None)
            reconcile_task(self.cfg, self.store, self.binding, 3, self.receipt, lambda: True,
                           read=lambda _: dict(number=3, state="open", type=dict(name="Task"), body=self.body),
                           write=lambda binding, n, body, head, fence: (fence(), setattr(self, "body", body)))
            observed_scope.assert_called_with(self.binding, "iteration", read=unittest.mock.ANY)
            observed_task.assert_called_with(self.binding, scope, 3, read=unittest.mock.ANY)
            for items in ([], [dict(issue=3, parent=9, status="Todo")], [dict(issue=3, parent=2, status="Done")]):
                scope["items"] = items
                self.store.state["scopeReconciliations"] = {}
                self.body = self.original
                with self.subTest(items), self.assertRaisesRegex(Refused, "moved or progressed"):
                    reconcile_task(
                        self.cfg, self.store, self.binding, 3, self.receipt, lambda: True,
                        read=lambda _: dict(number=3, state="open", type=dict(name="Task"), body=self.body),
                        write=Mock())

    def test_a_published_body_found_before_its_record_is_marked_survives_a_lost_race(self):
        self.reconcile()
        record = self.store.state["scopeReconciliations"][self.receipt]
        record["status"] = "pending"
        racing = RacingStore(1)
        racing.state, racing.tip = self.store.state, 0
        self.store = racing
        self.assertEqual(self.reconcile()["next"], "reassess-narrowed-task")
        self.assertEqual(self.store.state["scopeReconciliations"][self.receipt]["status"], "published")
        self.assertEqual(self.writes, [3])
        racing = RacingStore(8)
        racing.state, racing.tip = copy.deepcopy(self.store.state), 0
        racing.state["scopeReconciliations"] = {}
        racing.state["scopeReconciliations"][self.receipt] = dict(record, status="pending")
        self.store, self.body = racing, self.original
        with self.assertRaisesRegex(Refused, "needs journal reconciliation"):
            self.reconcile()
        racing = RacingStore(1)
        racing.state, racing.tip = copy.deepcopy(self.store.state), 0
        racing.state["scopeReconciliations"] = {}
        self.store, self.body = racing, self.original
        self.assertEqual(self.reconcile()["next"], "reassess-narrowed-task")
        self.assertEqual(self.store.state["scopeReconciliations"][self.receipt]["status"], "published")


class LinkExistingOwnersTests(unittest.TestCase):
    setUp = base.ScopeReconciliationTests.setUp

    def scenario(self, owners=None, merged=None, in_flight=True):
        base.ScopeReconciliationTests.setUp(self)
        if in_flight:
            self.report["criteria"][1]["inFlight"] = [dict(pr=51, head="b" * 40, source=dict(path="value.py"))]
        archive = Path(self.cfg["witness"]).with_suffix(".prior-work-evidence")
        self.store.state["actions"][self.receipt]["assessment"] = save_bytes(archive, canonical(self.report))
        self.owners = {51: [17]} if owners is None else owners
        self.merged = merged or {}
        self.body = self.original

    def read(self, args):
        if args[:2] == ["api", "graphql"]:
            number = int([a for a in args if a.startswith("pr=")][0][3:])
            merged = number in self.merged
            nodes = [dict(issue(n)) for n in (self.merged[number] if merged else self.owners[number])]
            return pull(number, "MERGED" if merged else "OPEN", nodes, headRefOid="b" * 40,
                        mergeCommit=dict(oid="c" * 40))
        return dict(number=3, state="open", type=dict(name="Task"), body=self.body)

    def write(self, binding, verb, number, body, head, fence):
        fence()
        self.writes.append(number)
        self.body = body

    def link(self, history=lambda: [], enabled=lambda: True):
        return module.link_existing_owners(self.cfg, self.store, self.binding, 3, self.receipt, enabled,
                                           read=self.read, write=self.write, history=history)

    def test_an_owner_note_is_refused_when_its_assessment_markers_or_ownership_no_longer_match(self):
        self.scenario(owners={51: [3]})
        self.assertEqual(self.link()["next"], "continue-existing-pr")
        self.assertEqual(self.writes, [])
        self.scenario(in_flight=False)
        self.assertEqual(self.link()["next"], "no-open-contribution")
        for change in (dict(status="reserved"), dict(disposition="rejected"), dict(issue=9)):
            self.scenario()
            with self.subTest(change), patch.dict(self.store.state["actions"][self.receipt], change), \
                    self.assertRaisesRegex(Refused, "current signed prior-work assessment"):
                self.link()
        self.scenario()
        self.store.state["retirement"] = dict(successor="x")
        with self.assertRaisesRegex(Refused, "current signed prior-work assessment"):
            self.link()
        self.scenario()
        self.link()
        published = self.body
        marker = published[published.index("<!-- process-existing-owners:"):].split(" -->")[0] + " -->"
        end = "<!-- /process-existing-owners -->"
        refusals = (
            ("inconsistent markers", published + "\n" + marker),
            ("inconsistent markers", published.replace(end, "")),
            ("inconsistent markers", published.replace(end, "") + marker + end.replace("/", "")),
            ("manual edit", published.replace("PR #51 (#17).", "PR #51 (#99).")),
            ("removed from its Task", published[:published.index(marker)]),
        )
        for message, body in refusals:
            self.body = body
            with self.subTest(message), self.assertRaisesRegex(Refused, message):
                self.link()
        for changes, message in ((dict(number=4), "original open Task"), (dict(state="closed"), "original open Task"),
                                 (dict(body="### Acceptance criteria\n\n- [ ] 1. Changed.\n"), "criteria changed")):
            self.scenario()
            original = self.read
            def stale(args, changes=changes, original=original):
                row = original(args)
                return row if args[:2] == ["api", "graphql"] else dict(row, **changes)
            with self.subTest(message=message), patch.object(self, "read", stale):
                with self.assertRaisesRegex(Refused, message):
                    self.link()

    def test_merged_sources_are_listed_once_verified_and_a_lost_race_is_reconciled(self):
        self.scenario(owners={51: [17]}, merged={60: [3]}, in_flight=True)
        landed = lambda: [dict(pulls=[dict(pr=60, tasks=[3], merge="c" * 40)])]
        result = self.link(history=landed)
        self.assertEqual(result["landedSources"], landed())
        self.assertIn("Merged PR #60 (#3), verified at " + "c" * 40 + ".", self.body)
        self.assertEqual(self.link(history=landed), result)
        self.assertEqual(self.writes, [3])
        self.scenario(owners={51: [17]}, merged={60: [4]})
        with self.assertRaisesRegex(Refused, "merged contribution ownership changed"):
            self.link(history=landed)
        self.scenario(owners={51: [17]})
        def shifting(binding, verb, number, body, head, fence):
            self.owners[51] = [18]
            fence()
        self.write = shifting
        with self.assertRaisesRegex(Refused, "Task ownership changed before linking"):
            self.link()
        self.scenario(owners={51: [17]})
        racing = RacingStore(8)
        racing.state = copy.deepcopy(self.store.state)
        self.store = racing
        with self.assertRaisesRegex(Refused, "needs journal reconciliation"):
            self.link()
