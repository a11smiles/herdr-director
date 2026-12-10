import copy
import json
import os
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"

TRACKER = {
    "kind": "github-project", "owner": "org", "number": 7, "statusField": "Status",
    "statuses": [{"name": "Todo", "setBy": ["lead"]}, {"name": "Done", "setBy": ["lead"], "refusal": "no"}],
    "scriptSetBy": ["lead"], "completion": {"status": "Done", "finished": ["Done"]},
    "questions": {"type": "Question", "statuses": ["Todo"]},
}
PROJECT = {"repository": {"slug": "org/demo"}, "labels": {"question": "question"},
           "review": {"codeReviewer": "codex"}, "owners": {"lead": ["decides"]}, "tracker": TRACKER}


class TrackerProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.module = runpy.run_path(str(SCRIPTS / "tracker_project.py"))
        self.error = self.module["ProjectError"]
        # The kit has a config.json, so read_project would apply the shared release settings; read the file as written.
        unchanged = SimpleNamespace(run_path=lambda path: {"effective_project": lambda data: data})
        patcher = patch.dict(self.module["read_project"].__globals__, runpy=unchanged)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, value):
        path = self.root / "project.json"
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        return str(path)

    def changed(self, **tracker):
        project = copy.deepcopy(PROJECT)
        for key, value in tracker.items():
            if value is KeyError:
                project["tracker"].pop(key)
            else:
                project["tracker"][key] = value
        return project

    def test_read_project_returns_every_value_and_defaults_what_is_absent(self):
        values = self.module["read_project"](self.write(PROJECT))
        self.assertEqual((values["repository"], values["label"], values["reviewer"]), ("org/demo", "question", "codex"))
        tracker = values["tracker"]
        self.assertEqual((tracker["kind"], tracker["owner"], tracker["number"], tracker["field"]),
                         ("github-project", "org", 7, "Status"))
        self.assertEqual(tracker["iteration_field"], "Iteration")
        self.assertEqual([(s["name"], s["setBy"], s["refusal"]) for s in tracker["statuses"]],
                         [("Todo", ["lead"], None), ("Done", ["lead"], "no")])
        self.assertEqual((tracker["acting"], tracker["complete"], tracker["finished"], tracker["question_type"],
                          tracker["question_statuses"]), (["lead"], "Done", ("Done",), "Question", ("Todo",)))
        self.assertEqual(self.module["read_project"](self.write({})),
                         {"repository": "", "tracker": None, "label": None, "reviewer": None})
        withfield = self.changed(iterationField="Sprint")
        self.assertEqual(self.module["read_project"](self.write(withfield))["tracker"]["iteration_field"], "Sprint")

    def test_read_project_refuses_unreadable_files_and_wrong_top_level_keys(self):
        cases = {
            "can't read": "{not json", "project.json must be an object": "[]",
            "repository.slug must be owner/name": {"repository": {"slug": "nowhere"}},
            "repository must be an object": {"repository": 3},
            "repository.slug must be a non-empty": {"repository": {}},
            "labels must be an object": {"labels": []},
            "labels.question must be": {"labels": {"question": 5}},
            "review.codeReviewer must be": {"review": {"codeReviewer": ""}},
        }
        for message, value in cases.items():
            with self.subTest(message), self.assertRaises(self.error) as raised:
                self.module["read_project"](self.write(value))
            self.assertIn(message, str(raised.exception))
        with self.assertRaises(self.error) as raised:
            self.module["read_project"](str(self.root / "missing.json"))
        self.assertIn("missing.json", str(raised.exception))

    def test_read_project_applies_the_shared_release_settings_when_the_kit_has_a_config(self):
        asked = []

        def run_path(path):
            asked.append(os.path.basename(path))
            return {"effective_project": lambda data: dict(data, repository={"slug": "shared/release"})}
        with patch.dict(self.module["read_project"].__globals__, runpy=SimpleNamespace(run_path=run_path)):
            self.assertEqual(self.module["read_project"](self.write({}))["repository"], "shared/release")
        self.assertEqual(asked, ["train_project.py"])

    def test_read_tracker_refuses_each_malformed_member_naming_its_key(self):
        read = self.module["read_tracker"]
        owners = PROJECT["owners"]
        cases = [
            ("tracker must be an object", [], owners), ("owners must be an object", TRACKER, []),
            ("tracker.kind", self.changed(kind="")["tracker"], owners),
            ("tracker.number must be a positive integer", self.changed(number=True)["tracker"], owners),
            ("tracker.number must be a positive integer", self.changed(number=0)["tracker"], owners),
            ("tracker.statusField", self.changed(statusField=None)["tracker"], owners),
            ("tracker.iterationField", self.changed(iterationField=1)["tracker"], owners),
            ("tracker.scriptSetBy is required", self.changed(scriptSetBy=KeyError)["tracker"], owners),
            ("tracker.completion must be an object", self.changed(completion=[])["tracker"], owners),
            ("tracker.completion.status names Nope",
             self.changed(completion={"status": "Nope", "finished": ["Done"]})["tracker"], owners),
            ("which comes before Done",
             self.changed(completion={"status": "Done", "finished": ["Todo"]})["tracker"], owners),
            ("tracker.questions is required", self.changed(questions=KeyError)["tracker"], owners),
            ("tracker.questions.statuses", self.changed(questions={"type": "Q", "statuses": []})["tracker"], owners),
            ("tracker.scriptSetBy names ghost, which owners doesn't hold",
             self.changed(scriptSetBy=["ghost"])["tracker"], owners),
        ]
        for message, tracker, given in cases:
            with self.subTest(message), self.assertRaises(self.error) as raised:
                read(tracker, given)
            self.assertIn(message, str(raised.exception))

    def test_read_statuses_refuses_empty_repeated_and_ownerless_statuses(self):
        read = self.module["read_statuses"]
        owners = {"lead": []}
        self.assertEqual(read({"statuses": [{"name": "A", "setBy": ["lead"]}]}, owners),
                         [{"name": "A", "setBy": ["lead"], "refusal": None}])
        entry = {"name": "A", "setBy": ["lead"]}
        cases = [({}, "tracker.statuses must be a non-empty list"), ({"statuses": [entry, entry]}, "repeats A"),
                 ({"statuses": ["A"]}, "tracker.statuses[0] must be an object"),
                 ({"statuses": [{"name": "A", "setBy": ["x"]}]}, "which owners doesn't hold"),
                 ({"statuses": [dict(entry, refusal="")]}, "tracker.statuses[0].refusal")]
        for tracker, message in cases:
            with self.subTest(message), self.assertRaises(self.error) as raised:
                read(tracker, owners)
            self.assertIn(message, str(raised.exception))
