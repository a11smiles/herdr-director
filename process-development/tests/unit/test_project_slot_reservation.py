import tempfile
import unittest

from kit.runtime.director import occupied_issues
from kit.runtime.review_repair import RepairCriteriaMissing
from kit.runtime.scope_intake import register_selected, start_group
from test_effects import MemoryStore, intake_context


class ProjectSlotReservationTests(unittest.TestCase):
    def test_malformed_sibling_does_not_discard_an_already_verified_issue(self):
        for invalid_read in (1, 2):
            with self.subTest(invalid_read=invalid_read), tempfile.TemporaryDirectory() as root:
                store = MemoryStore()
                store.state.update(owner={"machine":"host"}, scopeIntake={"issue":10,"since":"2026-12-01T00:00:00+00:00"})
                rows = [dict(issue=n, parent=9, status="Planned") for n in (41, 42)]
                sibling_reads = 0
                def observe(binding, row):
                    nonlocal sibling_reads
                    if row["issue"] == 42:
                        sibling_reads += 1
                        if sibling_reads == invalid_read:
                            raise RepairCriteriaMissing("missing numbered criterion")
                    return dict(createdAt="2026-12-02T00:00:00Z",closedByPullRequestsReferences=dict(totalCount=0)), ["One result"]
                ctx = intake_context(dict(machine="host", witness=root+"/head"), store, dict(slug="r",root=root),
                    dict(issues=rows,iteration="week"), [], 1, lambda:True, observe=observe, ready=lambda *_:True,
                    origin="start", capacity=lambda:(3,set()))
                row = rows[0]
                candidates = start_group(ctx, row, *observe(ctx.binding, row))
                self.assertEqual([selected["issue"] for selected, _, _ in candidates], [41])

    def test_parent_approval_arriving_mid_selection_releases_earlier_waiting_siblings_in_priority_order(self):
        store=MemoryStore()
        store.state.update(owner={"machine":"host"},scopeIntake={"issue":10,"since":"2026-12-01T00:00:00+00:00"})
        rows=[dict(issue=n,parent=9,status="Planned") for n in (41,42,43)]
        approved=False
        def coverage(issue):
            nonlocal approved
            if issue==43:
                approved=True
            return dict(issue=issue,ready=approved,next="ready" if approved else "await-requirement-review")
        def observe(binding,row):
            return dict(createdAt="2026-12-02T00:00:00Z",closedByPullRequestsReferences=dict(totalCount=0)),["One result"]
        with tempfile.TemporaryDirectory() as root:
            waiting=[dict(issue=n,ready=False,next="await-requirement-review") for n in (41,42)]
            ctx=intake_context(dict(machine="host",witness=root+"/head"),store,dict(slug="r",root=root),
                dict(issues=rows,iteration="week"),[],1,lambda:True,observe=observe,coverage=coverage,
                origin="start",capacity=lambda:(3,set()),pending=waiting)
            row=rows[2]
            approved=True
            group=start_group(ctx,row,*observe(ctx.binding,row))
        self.assertEqual([selected["issue"] for selected,_,_ in group],[41,42,43])

    def test_start_reserves_only_available_planned_siblings_before_the_first_architect_launch(self):
        store = MemoryStore()
        store.state.update(owner={"machine": "host"}, scopeIntake={"issue": 10, "since": "2026-12-01T00:00:00+00:00"})
        queue = {"iteration": "week", "issues": [
            {"issue": issue, "parent": parent, "status": "Planned"}
            for issue, parent in [(41, 9), (42, 9), (43, 9), (44, 9), (45, 12)]]}

        def observe(binding, row):
            # each sibling names the files it writes, none of them the same: siblings that name none start one at a time
            body = {"createdAt": "2026-12-02T00:00:00Z", "closedByPullRequestsReferences": {"totalCount": 0},
                    "body": "## Scope\n- `src/f%d.py`\n" % row["issue"]}
            return body, ["One result"]

        with tempfile.TemporaryDirectory() as root:
            result = register_selected({"machine": "host", "witness": root + "/head"}, store,
                                       {"slug": "r", "root": root}, queue, [], 1, lambda: True,
                                       observe=observe, ready=lambda *_: True, origin="start",
                                       capacity=lambda: (3, set()))
        self.assertEqual(result["issue"], 41)
        self.assertEqual(occupied_issues(store.state, set()), {41, 42, 43})
        self.assertEqual(set(store.state["tasks"]), {"41", "42", "43"})
        self.assertEqual(len({task["registrationOrigin"] for task in store.state["tasks"].values()}), 3)
