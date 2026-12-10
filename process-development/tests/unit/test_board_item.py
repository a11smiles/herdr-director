from pathlib import Path
import runpy
import unittest

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


class BoardItemTests(unittest.TestCase):
    def test_project_item_returns_the_issue_item_on_the_owners_project_with_its_status(self):
        board = runpy.run_path(str(SCRIPTS / "board.py"))
        calls = []

        def node(identifier, number, owner, status):
            return {"id": identifier, "project": {"number": number, "owner": {"login": owner}},
                    "fieldValueByName": {"name": status} if status else None}

        def gh(*args):
            calls.append(args)
            return {"data": {"repository": {"issue": {"projectItems": {"nodes": [
                node("A", 4, "org", "Todo"), node("B", 9, "other", "Todo"), node("C", 9, "org", None),
                node("D", 10, "org", "Done")]}}}}}

        self.assertEqual(board["project_item"](gh, "org", "9", "acme/demo", 12, "Status"), {"id": "C", "status": None})
        self.assertEqual(board["project_item"](gh, "org", "10", "acme/demo", 12, "Phase"), {"id": "D", "status": "Done"})
        self.assertIsNone(board["project_item"](gh, "org", "11", "acme/demo", 12, "Status"))
        self.assertIsNone(board["project_item"](gh, "nobody", "4", "acme/demo", 12, "Status"))
        args = calls[0]
        self.assertEqual(args[:3], ("api", "graphql", "-f"))
        for variable in ("owner=acme", "name=demo", "number=12", "statusField=Status"):
            self.assertIn(variable, args)
        self.assertIn("statusField=Phase", calls[1])
        with self.assertRaises((KeyError, TypeError)):
            board["project_item"](lambda *a: {"data": None}, "org", "9", "acme/demo", 12, "Status")
