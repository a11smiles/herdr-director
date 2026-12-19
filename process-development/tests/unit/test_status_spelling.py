"""A board status is the same status however the owner spells its case on GitHub: the settings may say In progress
while the board says In Progress, or the reverse, and starting a Task, counting the cap, a train's Ready and Merged
and the Question statuses all still work. A status the board does not have is refused in words."""
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import settings, tracker, train_tracker

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]), patch.dict(sys.modules):
    NAMES = runpy.run_path(str(SCRIPTS / "board.py"))
    CAP = runpy.run_path(str(SCRIPTS / "task_cap.py"))
    WRITE = runpy.run_path(str(SCRIPTS / "status_write.py"))
    PORTABLE = runpy.run_path(str(SCRIPTS / "gh_process.py"))

# (what the project's settings say, what the board says): the live case and its reverse.
SPELLINGS = (("In progress", "In Progress"), ("In Progress", "In progress"))


def project(working):
    statuses = ["Todo", "Planned", working, "Ready", "Merged", "Done", "Asked", "Answered", "Resolved"]
    return dict(repository=dict(slug="owner/repo"), owners={"architect": []},
                tracker=dict(kind="github-project", owner="owner", ownerType="User", number=5, statusField="Status",
                             scriptSetBy=["architect"], statuses=[dict(name=name, setBy=["architect"]) for name in statuses],
                             completion=dict(status="Done", finished=["Done"]),
                             questions=dict(type="Question", statuses=["Asked", "Answered", "Resolved"])))


def writer(tmp, working):
    """set_status.py loaded for a project whose settings spell the working status `working`."""
    folder = Path(tmp) / working.encode().hex() / ".process"  # the two spellings are one name on this file system
    folder.mkdir(parents=True)
    (folder / "project.json").write_text(json.dumps(project(working)))
    with patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(folder.parent)), \
            patch.object(sys, "path", [str(SCRIPTS), *sys.path]), patch.dict(sys.modules):
        return runpy.run_path(str(SCRIPTS / "set_status.py"))


def answered(value):
    return lambda args, cwd, timeout: subprocess.CompletedProcess(args, 0, json.dumps(value).encode(), b"")


class HelperTests(unittest.TestCase):
    def test_only_statuses_are_respelled_and_a_missing_option_is_refused_by_name_with_the_options_found(self):
        answer = {"data": {"node": {"status": {"name": "in PROGRESS"}, "value": {"name": "Unknown"},
                                    "labels": {"nodes": [{"name": "in progress"}]},
                                    "field": {"name": "Status", "options": [{"id": "a", "name": "todo"}, {"id": "b", "name": "Other"}]}}}}
        NAMES["project_spelling"](answer, ["Todo", "In Progress"])
        node = answer["data"]["node"]
        self.assertEqual((node["status"], node["value"], node["labels"]["nodes"], node["field"]["options"]),
                         ({"name": "In Progress"}, {"name": "Unknown"}, [{"name": "in progress"}],
                          [{"id": "a", "name": "Todo"}, {"id": "b", "name": "Other"}]))
        self.assertEqual(NAMES["option"](node["field"], "TODO")["id"], "a")
        with self.assertRaisesRegex(ValueError, r"^the project's Status field has no option Blocked \(its options: Todo, Other\)$"):
            NAMES["option"](node["field"], "Blocked")
        with self.assertRaisesRegex(ValueError, r"no option Todo \(its options: none\)"):
            NAMES["option"](None, "Todo")
        self.assertEqual(NAMES["names_of"]({"statuses": ["A", {"name": "B"}, 3]}), ["A", "B"])


class StartTaskTests(unittest.TestCase):
    def test_a_task_is_read_found_among_the_options_and_read_back_under_either_spelling(self):
        with tempfile.TemporaryDirectory() as tmp:
            for mine, theirs in SPELLINGS:
                with self.subTest(settings=mine, board=theirs):
                    self.start(writer(tmp, mine), mine, theirs)

    def start(self, script, mine, theirs):
        env = script["status_ids"].__globals__
        self.assertEqual(script["IN_PROGRESS"], mine)
        item = {"data": {"repository": {"issue": {"projectItems": {"nodes": [
            {"id": "item", "project": {"number": 5, "owner": {"login": "owner"}}, "fieldValueByName": {"name": theirs}}]}}}}}
        with patch.dict(env, run=answered(item)):
            # the current status is the settings' own name, so every comparison start-task makes with it holds
            self.assertEqual(script["project_item"]("owner/repo", 1), {"id": "item", "status": mine})
            script["read_back"](1, mine)
        board = {"id": "P", "field": {"id": "F", "options": [{"id": "o1", "name": "Todo"}, {"id": "o2", "name": theirs}]}}
        with patch.dict(env, PROJECT_IDS=[board]):
            self.assertEqual(script["status_ids"](mine), ("P", "F", "o2"))
            self.assertEqual(script["status_ids"](theirs), ("P", "F", "o2"))
            with self.assertRaisesRegex(script["Failure"], r"the project's Status field has no option Blocked "
                                                           r"\(its options: Todo, " + theirs + r"\)"):
                script["status_ids"]("Blocked")

    def test_the_cap_counts_a_task_under_work_under_either_spelling(self):
        with tempfile.TemporaryDirectory() as tmp:
            for mine, theirs in SPELLINGS:
                with self.subTest(settings=mine, board=theirs):
                    script = writer(tmp, mine)
                    node = lambda number, status: {"fieldValueByName": {"name": status}, "content": {
                        "__typename": "Issue", "number": number, "title": "t", "issueType": {"name": "Task"},
                        "repository": {"nameWithOwner": "owner/repo"}}}
                    page = {"data": {"user": {"projectV2": {"items": {"pageInfo": {"hasNextPage": False},
                                                                      "nodes": [node(1, theirs), node(2, "Todo"), node(3, mine)]}}}}}
                    with patch.dict(script["in_progress_tasks"].__globals__, run=answered(page)):
                        self.assertEqual([number for _, number, _ in script["in_progress_tasks"]()], [1, 3])
        # the cap the launch rules read, whose transport knows no settings
        row = lambda number, status: {"id": str(number), "isArchived": False, "status": {"name": status}, "content": {
            "__typename": "Issue", "number": number, "title": "t", "issueType": {"name": "Task"},
            "repository": {"nameWithOwner": "org/repo"}}}
        answers = [{"id": "P"}, {"data": {"node": {"items": {"pageInfo": {"hasNextPage": False}, "nodes": [
            row(1, "In progress"), row(2, "In Progress"), row(3, "Planned")]}}}}]
        limit = CAP["TaskLimit"]({"repository": {"slug": "org/repo"}, "tracker": {"number": 4, "owner": "org", "statusField": "Status"}},
                                 lambda *args, timeout=None: answers.pop(0))
        self.assertEqual([number for _, number, _ in limit.in_progress_tasks()], [1, 2])


class TrainAndQuestionTests(unittest.TestCase):
    def test_a_train_writes_ready_and_merged_by_the_options_id_and_reads_them_under_either_spelling(self):
        field = {"id": "F", "name": "Status", "options": [{"id": "r", "name": "ready"}, {"id": "m", "name": "MERGED"}]}
        calls = []
        def gh(*args, **kwargs):
            calls.append(args)
            return {"data": {"node": {"fieldValueByName": {"name": "ready" if "option=r" in calls[0] else "MERGED"}}}}
        self.assertEqual(WRITE["write_status"](gh, "P", "I", field, "Ready"), "Ready")
        self.assertIn("option=r", calls[0])
        del calls[:]
        self.assertEqual(WRITE["write_status"](gh, "P", "I", field, "Merged"), "Merged")
        self.assertIn("option=m", calls[0])
        with self.assertRaisesRegex(WRITE["Failure"], r"the project's Status field has no option Done \(its options: ready, MERGED\)"):
            WRITE["option_id"](field, "Done")
        with self.assertRaises(WRITE["Mismatch"]):
            WRITE["write_status"](lambda *a, **k: {"data": {"node": {"fieldValueByName": {"name": "Todo"}}}}, "P", "I", field, "Ready")
        # the train commands' transport puts what it reads into the settings' spelling, and the rollup knows it
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / ".process"
            folder.mkdir()
            (folder / "project.json").write_text(json.dumps(project("In progress")))
            with patch.dict(os.environ, PROCESS_PROJECT_ROOT=tmp), patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
                read = lambda name: PORTABLE["project_answer"]({"data": {"node": {
                    "id": "issue", "issueType": {"name": "Task"}, "projectItems": {
                        "totalCount": 1, "pageInfo": {"hasNextPage": False},
                        "nodes": [{"id": "i", "isArchived": False, "project": {"id": "P"}, "value": {"name": name}}]}}}})
                config = SimpleNamespace(ready="Ready", merged="Merged", done="Done")
                for shown, known in (("merged", "Merged"), ("READY", "Ready"), ("done", "Done"), ("IN PROGRESS", ("other", "In progress"))):
                    rollup = train_tracker.TrainTracker(SimpleNamespace(config=config, call=lambda *args, shown=shown: read(shown)),
                                                        "P", {"name": "Status"})
                    self.assertEqual(rollup.read("issue"), ("Task", known))

    def test_the_question_statuses_and_the_board_queue_are_read_under_either_spelling(self):
        binding = dict(slug="owner/repo", project=project("In progress"))
        def board(*names):
            def read(args):
                if args[0] == "project":
                    return {"id": "P"}
                nodes = [{"id": "i%d" % n, "isArchived": False, "status": {"name": name},
                          "content": {"__typename": "Issue", "id": "n%d" % n, "number": n, "repository": {"nameWithOwner": "owner/repo"}}}
                         for n, name in enumerate(names, 1)]
                return {"data": {"node": {"items": {"totalCount": len(nodes), "pageInfo": {"hasNextPage": False}, "nodes": nodes}}}}
            return read
        queue = lambda status, *names: [row["issue"] for row in tracker.status_queue(binding, status, read=board(*names))["items"]]
        self.assertEqual(queue("Answered", "answered", "Answered", "Asked", "ANSWERED"), [1, 2, 4])
        self.assertEqual(queue("Asked", "asked", "Resolved"), [1])
        self.assertEqual(queue("Resolved", "asked", "RESOLVED"), [2])
        self.assertEqual(queue("In progress", "In Progress", "In progress", "Todo"), [1, 2])
        # the reverse: the settings say In Progress and the board still says In progress
        binding = dict(slug="owner/repo", project=project("In Progress"))
        self.assertEqual(queue("In Progress", "In progress", "Planned"), [1])


if __name__ == "__main__":
    unittest.main()
