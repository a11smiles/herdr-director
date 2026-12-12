"""Tests for ../lib/board.py (#486), the project-2 item-Status read that ../../scripts/set_status.py loads, and for
set_status.py's library bootstrap. Each TestCase class covers one function, named in its docstring. Library rows test
only the library's own contract (F-ALL-5): set-status.sh's command behavior stays in
../../scripts/tests/run_set_status.py. The gh caller is a recording fake passed in, so no test runs gh. Copies go in a
fresh temporary folder, never the live repository.

Usage: python3 -I -B run_board.py
"""
import ast
import importlib.util
import json
import os
import shutil
import sys
import types
import unittest

here = os.path.dirname(os.path.abspath(__file__))
hooks = os.path.dirname(here)
root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(hooks))))  # <root>/.process/adapters/claude/hooks
scripts = os.path.join(root, ".process", "scripts")  # the kit's set_status.py (#1831); .claude/scripts holds a wrapper
# The shipped set_status.py imports board.py beside itself; a project's older one loads the hook library's copy.
SHIPPED = os.path.exists(os.path.join(scripts, "board.py"))
BOARD_PARTS = (".process", "scripts", "board.py") if SHIPPED else (".claude", "hooks", "lib", "board.py")
BOARD = os.path.join(scripts, "board.py") if SHIPPED else os.path.join(hooks, "lib", "board.py")

# Loaded by path, since python3 -I leaves this folder off sys.path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("library", os.path.join(hooks, "lib", "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
board = library.load("board")
spec = importlib.util.spec_from_file_location("run_hookio", os.path.join(here, "run_hookio.py"))
run_hookio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_hookio)

# ITEM_QUERY as set_status.py held it at be1476d, with the Status field's name a variable (#2362).
ITEM_QUERY = """query($owner: String!, $name: String!, $number: Int!, $statusField: String!) {
  repository(owner: $owner, name: $name) { issue(number: $number) { projectItems(first: 100) { nodes {
    id
    project { number owner { ... on Organization { login } ... on User { login } } }
    fieldValueByName(name: $statusField) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
  } } } }
}"""
# The names set_status.py keeps for its callers (start_task.py, open_pr.py, plan_status.py, status_report.py).
KEPT = ("gh", "Failure", "OWNER", "PROJECT", "REPOSITORY", "project_item")
TIMEOUT = 10


def node(item_id, number, login, status):
    owner = {"login": login} if login is not None else {}
    return {"id": item_id, "project": {"number": number, "owner": owner},
            "fieldValueByName": {"name": status} if status is not None else None}


def gh_output(nodes):
    return {"data": {"repository": {"issue": {"projectItems": {"nodes": nodes}}}}}


def recording(value):
    """A fake gh that records each call's arguments and returns value."""
    calls = []

    def gh(*args, **options):
        calls.append((args, options))
        return value
    return gh, calls


def load_set_status():
    """<root>/.process/scripts/set_status.py as a new module object; it runs nothing at import."""
    spec = importlib.util.spec_from_file_location("set_status", os.path.join(scripts, "set_status.py"))
    set_status = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(set_status)
    return set_status


class HookCase(run_hookio.HookCase):
    prefix = "kit-board-"


class ModuleTests(unittest.TestCase):
    """lib/board.py itself: the query, byte for byte; it loads no module (no scripts/), parses as Python 3.9, and
    isn't registered in sys.modules."""

    def test_holds_the_item_query_and_loads_no_module(self):
        self.assertEqual(board.ITEM_QUERY, ITEM_QUERY)
        self.assertEqual([name for name, value in vars(board).items() if isinstance(value, types.ModuleType)], [])
        with open(os.path.join(hooks, "lib", "board.py")) as f:
            tree = ast.parse(f.read(), feature_version=(3, 9))
        self.assertEqual([n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))], [])
        self.assertFalse(any(value is board for value in sys.modules.values()))


class ProjectItemTests(unittest.TestCase):
    """project_item(gh, owner, project, repository, number, status_field): one query through the gh passed in, values
    (the Status field's name included) as GraphQL variables; the first item on the owner's project, or None; output of
    the wrong shape raises."""

    def test_asks_one_query_with_the_values_as_variables(self):
        gh, calls = recording(gh_output([]))
        self.assertIsNone(board.project_item(gh, "OtherOrg", "5", "Acme/widgets", 7, "Stage"))
        self.assertEqual(calls, [(("api", "graphql", "-f", "query=" + ITEM_QUERY, "-f", "owner=Acme", "-f",
                                   "name=widgets", "-F", "number=7", "-f", "statusField=Stage"), {})])

    def test_the_query_names_no_field_literally(self):
        self.assertNotIn('name: "', board.ITEM_QUERY)
        self.assertIn("fieldValueByName(name: $statusField)", board.ITEM_QUERY)

    def test_returns_the_first_item_on_the_owners_project(self):
        decoys = [node("user", 5, None, "Done"), node("other_org", 5, "Elsewhere", "Done"),
                  node("project_3", 3, "OtherOrg", "Done")]
        for nodes, expected in ((decoys, None), ([], None),
                                (decoys + [node("hit", 5, "OtherOrg", "Planned"), node("later", 5, "OtherOrg", "Todo")],
                                 {"id": "hit", "status": "Planned"}),
                                ([node("unset", 5, "OtherOrg", None)], {"id": "unset", "status": None})):
            with self.subTest(nodes=nodes):
                gh, _ = recording(gh_output(nodes))
                self.assertEqual(board.project_item(gh, "OtherOrg", "5", "Acme/widgets", 7, "Status"), expected)

    def test_output_of_the_wrong_shape_raises_key_error_or_type_error(self):
        for value, error in (({}, KeyError), ({"data": {"repository": None}}, TypeError),
                             (gh_output([{"id": "x", "project": {"number": 5}}]), KeyError),
                             (gh_output([{"id": "x", "project": None}]), TypeError)):
            with self.subTest(value=value):
                gh, _ = recording(value)
                with self.assertRaises(error):
                    board.project_item(gh, "OtherOrg", "5", "Acme/widgets", 7, "Status")


class SetStatusBootstrapTests(HookCase):
    """set_status.py's library bootstrap: project_item is a one-line wrapper over lib/board.py with its own gh, OWNER
    and PROJECT; it finds lib/ beside its real path, not beside a link to it, and writes no lib/__pycache__."""

    def copy_set_status(self, name):
        """A copy of lib/ at <name>/.claude/hooks/lib and of set_status.py, the modules beside it that it imports
        (board.py among them) and project.json at <name>/.process (the kit's layout); returns set_status.py's path."""
        run_hookio.HookCase.copy_hooks(self, os.path.join(name, ".claude", "hooks"))
        kit = os.path.join(self.tmp, name, ".process")
        os.makedirs(os.path.join(kit, "scripts"))
        shutil.copy(os.path.join(root, ".process", "project.json"), kit)
        for module in ("criteria.py", "train_project.py", "board.py", "gh_process.py", "agent_logs.py"):
            if os.path.exists(os.path.join(scripts, module)):  # an older project's set_status.py imports fewer
                shutil.copy(os.path.join(scripts, module), os.path.join(kit, "scripts"))  # set_status.py imports them
        return shutil.copy(os.path.join(scripts, "set_status.py"), os.path.join(kit, "scripts"))

    def test_project_item_passes_its_own_gh_owner_and_project_to_board(self):
        set_status = load_set_status()
        for name in KEPT:
            with self.subTest(name=name):
                self.assertIn(name, vars(set_status))
        self.assertEqual(set_status.board.__file__, BOARD)
        self.assertNotIn("ITEM_QUERY", vars(set_status))
        if not SHIPPED:  # the shipped set_status.py imports board.py from its own folder, with no hook library
            self.assertFalse(any(value is set_status.board or value is set_status.library
                                 for value in sys.modules.values()))
        calls = []
        set_status.board = types.SimpleNamespace(project_item=lambda *args: calls.append(args) or {"id": "x"})
        self.assertEqual(set_status.project_item("Acme/widgets", 7), {"id": "x"})
        with open(os.path.join(root, ".process", "project.json"), encoding="utf-8") as f:
            tracker = json.load(f)["tracker"]  # the project data set_status.py reads
        self.assertEqual(1, len(calls))
        self.assertTrue(callable(calls[0][0]))  # set_status's gh, with the call's timeout
        self.assertEqual(calls[0][1:], (tracker["owner"], str(tracker["number"]), "Acme/widgets", 7,
                                        tracker["statusField"]))

    def test_a_linked_set_status_loads_the_library_beside_its_real_path(self):
        code = """import importlib.util, sys
spec = importlib.util.spec_from_file_location('set_status', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print(module.board.__file__)
"""
        real = self.copy_set_status("real")
        link = os.path.join(self.tmp, "link")
        os.mkdir(link)
        os.symlink(real, os.path.join(link, "set_status.py"))
        result = self.run_raw(b"", target=[sys.executable, "-I", "-B", "-c", code,
                                           os.path.join(link, "set_status.py")], timeout=TIMEOUT)
        self.assertEqual((result.code, result.out, result.err),
                         (0, os.path.join(self.tmp, "real", *BOARD_PARTS) + "\n", ""))

    def test_writes_no_library_bytecode(self):
        code = """import importlib.util, sys
sys.dont_write_bytecode = False
spec = importlib.util.spec_from_file_location('set_status', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
"""
        path = self.copy_set_status("copy")
        result = self.run_raw(b"", target=[sys.executable, "-I", "-c", code, path], timeout=TIMEOUT)
        self.assertEqual((result.code, result.out, result.err), (0, "", ""))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "copy", ".claude", "hooks", "lib", "__pycache__")))
        cache = os.path.join(self.tmp, "copy", ".process", "scripts", "__pycache__")
        self.assertFalse([n for n in (os.listdir(cache) if os.path.isdir(cache) else []) if n.startswith("board.")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
