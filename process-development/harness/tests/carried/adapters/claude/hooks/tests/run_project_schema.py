"""Discover hook project-key reads and require documented schema properties.

Usage: python3 -I -B run_project_schema.py
The scanner follows aliases in JSON project readers and literal dotted keys in
project_value calls. Probe source below verifies newly consumed keys are found;
the guard does not depend on a manually maintained list of optional keys.
"""
import ast
import copy
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[5]
HOOKS = ROOT / ".process/adapters/claude/hooks"


def consumed_keys(source):
    tree = ast.parse(source)
    found = set()
    file_names = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(value, ast.Constant) and value.value == "project.json"
                for value in ast.walk(node.value)):
            file_names.update(target.id for target in node.targets if isinstance(target, ast.Name))
    for function in (node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        nodes = list(ast.walk(function))
        project_reader = any((isinstance(node, ast.Name) and node.id in file_names)
                             or (isinstance(node, ast.Constant) and node.value == "project.json") for node in nodes)
        aliases = {}

        def path(node):
            if isinstance(node, ast.Name):
                return aliases.get(node.id)
            if isinstance(node, ast.IfExp):
                return path(node.body)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                base = path(node.func.value)
                key = node.args[0] if node.args else None
            elif isinstance(node, ast.Subscript):
                base, key = path(node.value), node.slice
            else:
                return None
            if base is not None and isinstance(key, ast.Constant) and isinstance(key.value, str):
                return base + (key.value,)
            return None

        for node in nodes:
            if not isinstance(node, ast.Assign):
                continue
            if any(isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                   and ((project_reader and isinstance(value.func.value, ast.Name) and value.func.value.id == "json"
                         and value.func.attr in ("load", "loads"))
                        or value.func.attr == "read_project") for value in ast.walk(node.value)):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        aliases[target.id] = ()
        # Resolve alias chains independently of AST traversal nesting order.
        for _ in range(len(nodes)):
            before = dict(aliases)
            for node in nodes:
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        pairs = (zip(target.elts, node.value.elts) if isinstance(target, (ast.Tuple, ast.List))
                                 and isinstance(node.value, (ast.Tuple, ast.List)) else [(target, node.value)])
                        for left, right in pairs:
                            value = path(right)
                            if isinstance(left, ast.Name) and value is not None:
                                aliases[left.id] = value
            if aliases == before:
                break
        for node in nodes:
            value = path(node)
            if value:
                found.add(".".join(value))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "project_value":
                found.update(arg.value for arg in node.args if isinstance(arg, ast.Constant)
                             and isinstance(arg.value, str) and "." in arg.value)
    return found


def undocumented(schema, paths):
    missing = []
    for path in sorted(paths):
        value = schema
        for name in path.split("."):
            value = value.get("properties", {}).get(name, {})
        if not value.get("description") or not ("type" in value or "$ref" in value):
            missing.append(path)
    return missing


class ConsumedKeyTests(unittest.TestCase):
    def test_every_consumed_hook_key_is_documented(self):
        schema = json.loads((ROOT / ".process/project.schema.json").read_text())
        paths = set()
        for source in HOOKS.rglob("*.py"):
            if "tests" not in source.relative_to(HOOKS).parts:
                paths.update(consumed_keys(source.read_text(encoding="utf-8")))
        self.assertTrue({"tracker.owner", "tracker.number", "repository.slug"}.issubset(paths), paths)
        self.assertEqual(undocumented(schema, paths), [])

    def test_a_newly_consumed_key_is_discovered_without_an_allowlist(self):
        source = '''
def read_project():
    filename = "project.json"
    root = json.loads(data)
    tracker, repository = root.get("tracker"), root.get("repository")
    owner = tracker.get("owner")
    return repository["newSetting"], hookio.project_value(root, "scripts.newCommand", str)
'''
        schema = json.loads((ROOT / ".process/project.schema.json").read_text())
        self.assertEqual(undocumented(schema, consumed_keys(source)),
                         ["repository.newSetting", "scripts.newCommand"])

    def test_removing_each_consumed_definition_is_detected(self):
        schema = json.loads((ROOT / ".process/project.schema.json").read_text())
        paths = set()
        for source in HOOKS.rglob("*.py"):
            if "tests" not in source.relative_to(HOOKS).parts:
                paths.update(consumed_keys(source.read_text(encoding="utf-8")))
        for path in paths:
            with self.subTest(key=path):
                mutant = copy.deepcopy(schema)
                node = mutant
                names = path.split(".")
                for name in names[:-1]:
                    node = node.get("properties", {}).get(name, {})
                node.get("properties", {}).pop(names[-1], None)
                self.assertIn(path, undocumented(mutant, [path]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
