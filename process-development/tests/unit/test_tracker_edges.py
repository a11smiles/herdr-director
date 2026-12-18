from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import tracker
from kit.runtime.tracker import Refused, query, selection_queue, status_queue, task_readiness
from test_tracker import TrackerTests as Base


class TrackerEdgeTests(unittest.TestCase):
    setUp = Base.setUp
    page = Base.page

    def test_query_returns_json_and_refuses_an_unavailable_project_read(self):
        with patch.object(tracker.subprocess, "run", return_value=Mock(returncode=0, stdout='{"id":"P"}')) as run:
            self.assertEqual(query(["project", "view"]), {"id": "P"})
        self.assertEqual(run.call_args.args[0], ["gh", "project", "view"])
        with patch.object(tracker.subprocess, "run", return_value=Mock(returncode=1, stdout="")):
            with self.assertRaisesRegex(Refused, "inventory unavailable"):
                query(["project", "view"])

    def test_project_inventory_refuses_bad_registrations_identities_and_pagination(self):
        def read(metadata, *pages):
            return Mock(side_effect=[metadata, *pages])
        with self.subTest("registration"):
            for change in (dict(kind="other"), dict(number=0), dict(number="2")):
                config = deepcopy(self.config)
                config["project"]["tracker"].update(change)
                with self.assertRaisesRegex(Refused, "invalid GitHub Project registration"):
                    status_queue(config, "Complete", read=read({"id": "P"}))
        for metadata in ({"id": ""}, {"id": 5}):
            with self.subTest(metadata=metadata), self.assertRaisesRegex(Refused, "identity unavailable"):
                status_queue(self.config, "Complete", read=read(metadata))
        archived = self.page(1, archived=True, count=1)
        self.assertEqual(status_queue(self.config, "Complete", read=read({"id": "P"}, archived))["items"], [])
        unreadable = self.page(1, count=1)
        unreadable["data"]["node"]["items"]["nodes"][0]["content"] = None
        with self.assertRaisesRegex(Refused, "unreadable item"):
            status_queue(self.config, "Complete", read=read({"id": "P"}, unreadable))
        draft = self.page(1, count=1)
        draft["data"]["node"]["items"]["nodes"][0]["content"]["__typename"] = "DraftIssue"
        self.assertEqual(status_queue(self.config, "Complete", read=read({"id": "P"}, draft))["items"], [])
        for label, pages in {"maybe": [self.page(1, "c")], "empty cursor": [self.page(1, "")],
                             "repeated cursor": [self.page(1, "c"), self.page(2, "c", count=2)]}.items():
            if label == "maybe":
                pages[0]["data"]["node"]["items"]["pageInfo"]["hasNextPage"] = "maybe"
            with self.subTest(label), self.assertRaisesRegex(Refused, "incomplete project pagination"):
                status_queue(self.config, "Complete", read=read({"id": "P"}, *pages))

    def selection_row(self, number, *, status="Planned", iteration="A", labels=None, pulls=None, state="OPEN", kind="Task"):
        response = self.page(number, count=1)
        node = response["data"]["node"]
        node["iterationField"] = dict(configuration=dict(
            iterations=[dict(id="A", title="MVP1", startDate="2026-12-01", duration=7)], completedIterations=[]))
        row = node["items"]["nodes"][0]
        row.update(status=dict(name=status), iteration=dict(iterationId=iteration))
        row["content"].update(state=state, issueType=dict(name=kind), createdAt="2026-11-01T00:00:00Z", updatedAt="2026-12-02",
                              parent=None, labels=labels or dict(totalCount=0, nodes=[]),
                              closedByPullRequestsReferences=pulls or dict(totalCount=0, nodes=[]))
        return response

    def test_selection_refuses_unregistered_streams_and_ambiguous_iterations_and_reports_tracked_work(self):
        today = date(2026, 12, 3)
        self.config["project"].update(labels=dict(stream=["stream:tools"]),
                                      tracker=dict(self.config["project"]["tracker"], doneStatus="Done", openStatuses=["In Progress", "Planned"]),
                                      train=dict(mergedStatus="Merged"))
        def select(*pages, **options):
            return selection_queue(self.config, today, read=Mock(side_effect=[{"id": "P"}, *pages]), **options)
        with self.assertRaisesRegex(Refused, "stream is not registered"):
            select(streams=["stream:other"])
        broken = self.selection_row(1)
        broken["data"]["node"]["iterationField"] = dict(__typename="X")
        with self.assertRaisesRegex(Refused, "invalid Project iteration field"):
            select(broken)
        for duration in (0, "7"):
            page = self.selection_row(1)
            page["data"]["node"]["iterationField"]["configuration"]["iterations"][0]["duration"] = duration
            with self.subTest(duration=duration), self.assertRaisesRegex(Refused, "iteration duration"):
                select(page)
        page = self.selection_row(1)
        page["data"]["node"]["iterationField"]["configuration"]["iterations"].append(
            dict(id="B", title="MVP2", startDate="2026-12-02", duration=7))
        with self.assertRaisesRegex(Refused, "no unique current Project iteration"):
            select(page)
        done = self.selection_row(5, status="Merged", state="CLOSED")
        pulls = dict(totalCount=1, nodes=[dict(number=90, updatedAt="x", headRefOid="a" * 40, state="OPEN")])
        active = self.selection_row(6, status="In Progress", pulls=pulls, labels=dict(totalCount=1, nodes=[dict(name="stream:tools")]))
        planned = self.selection_row(7, labels=dict(totalCount=1, nodes=[dict(name="stream:tools")]))
        for index, response in enumerate((done, active, planned), 1):
            response["data"]["node"]["items"]["totalCount"] = 3
            response["data"]["node"]["items"]["pageInfo"].update(hasNextPage=index < 3, endCursor=f"c{index}")
        result = select(done, active, planned, include_items=True, tracked={5, 6}, streams=["stream:tools"])
        self.assertEqual(result["finished"], [5])
        self.assertEqual([(row["issue"], row["status"]) for row in result["existing"]], [(6, "In Progress")])
        self.assertEqual(result["existing"][0]["closingPulls"], pulls)
        self.assertEqual([row["issue"] for row in result["issues"]], [7])
        self.assertEqual(result["issues"][0]["item"], "pi7")
        with self.subTest("a label inventory that no longer matches its count is refused"):
            changed = self.selection_row(8, labels=dict(totalCount=2, nodes=[dict(name="stream:tools")]))
            with self.assertRaisesRegex(Refused, "label inventory is incomplete"):
                selection_queue(self.config, today, streams=["stream:tools"],
                                read=Mock(side_effect=[{"id": "P"}, changed, [[dict(name="stream:tools")]]]))

    def test_a_registered_not_ready_delivery_stays_queued_after_its_iteration_closes(self):
        today = date(2026, 12, 3)
        self.config["project"].update(labels=dict(stream=[]),
                                      tracker=dict(self.config["project"]["tracker"], doneStatus="Done", openStatuses=["Planned"]),
                                      train=dict(mergedStatus="Merged"))
        pulls = dict(totalCount=1, nodes=[dict(number=90, updatedAt="x", headRefOid="a" * 40, state="OPEN")])
        rows = [self.selection_row(4, status="Not Ready", iteration="Z", pulls=pulls),
                self.selection_row(5, status="Not Ready", iteration="Z", pulls=pulls),
                self.selection_row(6, status="Planned", iteration="Z", pulls=pulls),
                self.selection_row(7, status="Not Ready", iteration="Z"),
                self.selection_row(8)]
        for index, response in enumerate(rows, 1):
            node = response["data"]["node"]
            node["iterationField"]["configuration"]["completedIterations"] = [dict(id="Z", title="Old", startDate="2026-11-01", duration=7)]
            node["items"]["totalCount"] = len(rows)
            node["items"]["pageInfo"].update(hasNextPage=index < len(rows), endCursor=f"c{index}")
        def select(**options):
            return selection_queue(self.config, today, read=Mock(side_effect=[{"id": "P"}, *rows]), **options)
        carried = select(include_items=True, tracked={4, 6, 7}, selected="MVP1")
        self.assertEqual([(row["issue"], row["iteration"]) for row in carried["issues"]], [(4, "Z"), (8, "A")])
        self.assertEqual(carried["iteration"], "A")
        self.assertEqual([row["issue"] for row in select(tracked={4}, selected="MVP1")["issues"]], [8])
        with self.subTest("with no iteration named, the earlier iteration is worked first and the later one follows"):
            rows[2]["data"]["node"]["items"]["nodes"][0]["status"]["name"] = "In Progress"
            self.config["project"]["tracker"]["openStatuses"] = ["In Progress", "Planned"]
            queue = select(include_items=True)
            self.assertEqual((queue["iteration"], [(row["issue"], row["iteration"]) for row in queue["issues"]]),
                             ("Z", [(4, "Z"), (5, "Z"), (7, "Z"), (8, "A")]))
            self.assertEqual([(row["issue"], row["iteration"]) for row in queue["existing"]], [(6, "Z")])
            self.assertEqual(queue["earlier"], [dict(iteration="Z", title="Old", tasks=[
                dict(issue=4, status="Not Ready"), dict(issue=5, status="Not Ready"), dict(issue=6, status="In Progress"),
                dict(issue=7, status="Not Ready")])])

    def test_readiness_without_a_measured_sizing_has_no_gaps(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / ".process").mkdir()
            (Path(root) / ".process/project.json").write_text(json.dumps(dict(tracker=dict(requirementSizing=True))))
            ready = Mock(returncode=0, stdout=b"Ready: every checked condition holds.\n")
            with patch.object(tracker.subprocess, "run", return_value=ready), \
                    patch("kit.runtime.settings.project_settings", return_value=dict(tracker=dict(requirementSizing=True))), \
                    patch("kit.runtime.config.project_binding", return_value=dict(slug="r")), \
                    patch("kit.runtime.requirement_size.task_sizing", return_value=None):
                self.assertEqual(task_readiness(root, 7), dict(issue=7, ready=True, gaps=[], notes=[], size=None))
