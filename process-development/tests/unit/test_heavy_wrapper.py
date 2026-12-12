"""scripts/heavy_wrapper.py: the trusted heavy-run wrapper and installed-script markers resolved into a project's settings."""
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[2] / "kit/scripts"


class HeavyWrapperTests(unittest.TestCase):
    def test_the_process_marker_becomes_the_installed_wrapper_and_other_settings_are_kept(self):
        resolve = runpy.run_path(str(SCRIPTS / "heavy_wrapper.py"))["project_with_wrapper"]
        installed = str(SCRIPTS / "heavy-lane.sh")
        project = {"heavyRuns": {"wrapper": "@process", "limit": 2}}
        resolved = resolve(project)
        self.assertEqual(resolved["heavyRuns"], {"wrapper": installed, "limit": 2})
        self.assertEqual(project["heavyRuns"]["wrapper"], "@process")  # the caller's project is not changed
        for runs in ({"wrapper": "/usr/local/bin/mine"}, {}, "not a mapping", None, ["@process"]):
            with self.subTest(runs):
                self.assertEqual(resolve({"heavyRuns": runs})["heavyRuns"], runs)
        self.assertNotIn("heavyRuns", resolve({"name": "p"}))

    def test_matrix_commands_resolve_installed_script_markers_only_when_asked(self):
        resolve = runpy.run_path(str(SCRIPTS / "heavy_wrapper.py"))["project_with_wrapper"]
        program = str(SCRIPTS / "state.sh")
        matrix = [{"id": "a", "command": ["@process/scripts/state.sh", "--flag", 5, "plain"]}, {"id": "b", "command": "not a list"},
                  "not a row", {"id": "c"}]
        project = {"matrix": matrix}
        self.assertEqual(resolve(project)["matrix"], matrix)
        rows = resolve(project, resolve_matrix=True)["matrix"]
        self.assertEqual(rows[0], {"id": "a", "command": [program, "--flag", 5, "plain"]})
        self.assertEqual(rows[1:], matrix[1:])
        self.assertEqual(matrix[0]["command"][0], "@process/scripts/state.sh")
        self.assertEqual(resolve({"matrix": "none"}, resolve_matrix=True)["matrix"], "none")
        with self.assertRaises(ValueError):
            resolve({"matrix": [{"command": ["@process/scripts/missing.sh"]}]}, resolve_matrix=True)
        with self.assertRaises(ValueError):
            resolve({"matrix": [{"command": ["@process/elsewhere/x"]}]}, resolve_matrix=True)

    def test_a_copy_outside_a_kit_leaves_the_project_as_given(self):
        with tempfile.TemporaryDirectory() as folder:
            scripts = Path(folder) / "scripts"
            scripts.mkdir()
            shutil.copy(SCRIPTS / "heavy_wrapper.py", scripts)
            resolve = runpy.run_path(str(scripts / "heavy_wrapper.py"))["project_with_wrapper"]
            project = {"matrix": [{"command": ["@process/scripts/state.sh"]}], "heavyRuns": {"wrapper": "@process"}}
            resolved = resolve(project, resolve_matrix=True)
            self.assertEqual(resolved["matrix"], project["matrix"])  # no config.json beside it: nothing is resolved
            self.assertEqual(resolved["heavyRuns"], {"wrapper": "@process"}, "no wrapper beside it: nothing to resolve")
            (scripts / "heavy-lane.sh").write_text("#!/bin/sh\n")
            resolved = resolve(project, resolve_matrix=True)
            self.assertEqual(resolved["heavyRuns"], {"wrapper": str(scripts.resolve() / "heavy-lane.sh")})

    def test_the_in_kit_resolver_leaves_the_project_without_a_config_or_a_shipped_wrapper(self):
        resolve = runpy.run_path(str(SCRIPTS / "heavy_wrapper.py"))["project_with_wrapper"]
        project = {"matrix": [{"command": ["@process/scripts/state.sh"]}], "heavyRuns": {"wrapper": "@process"}}
        with mock.patch.object(Path, "is_file", return_value=False):
            with mock.patch.object(Path, "glob", return_value=iter(())):
                self.assertEqual(resolve(project, resolve_matrix=True), project)  # no wrapper shipped: left as given
            resolved = resolve(project, resolve_matrix=True)  # no config beside the kit: matrix left as given
        self.assertEqual(resolved["matrix"], project["matrix"])
        self.assertEqual(resolved["heavyRuns"], {"wrapper": str(SCRIPTS.resolve() / "heavy-lane.sh")})


if __name__ == "__main__":
    unittest.main()
