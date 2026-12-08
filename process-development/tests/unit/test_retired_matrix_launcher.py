import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
LEGACY = ".process/project/train-check.sh"
CHECK = ["sh", LEGACY, "check:tests"]


class RetiredLauncherTests(unittest.TestCase):
    def test_trusted_base_selects_only_the_known_retired_launcher(self):
        runner = runpy.run_path(str(ROOT / ".process/scripts/qa-matrix.py"))
        fixture = ROOT / "process-development/tests/fixtures/legacy-pnpm-offline-launcher.txt"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)

            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()

            def commit():
                git("add", "-A")
                git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "matrix")
                return git("rev-parse", "HEAD")

            git("init", "-q")
            launcher = directory / LEGACY
            launcher.parent.mkdir(parents=True)
            config = directory / ".process/project.json"
            rows = [{"id": "known", "command": CHECK},
                    {"id": "other", "command": ["sh", "missing-tool", "x"]},
                    {"id": "cwd", "command": CHECK, "cwd": "other"},
                    {"id": "args", "command": CHECK + ["extra"]}]
            config.write_text(json.dumps({"matrix": rows}))
            launcher.write_bytes(fixture.read_bytes() + b"# modified\n")
            modified = commit()
            launcher.write_bytes(fixture.read_bytes())
            base = commit()
            read = runner["read_base_project"]
            self.assertEqual(read(tmp, base)["matrix"], rows)
            launcher.unlink()
            config.write_text(json.dumps({"matrix": [{"id": "known", "command": ["false"]}]}))
            commit()
            self.assertEqual(read(tmp, modified)["matrix"], rows)
            measured = read(tmp, base)["matrix"]
            self.assertEqual(measured[1:], rows[1:])
            self.assertEqual(measured[0]["command"], ["@process/scripts/pnpm-offline-check", "check:tests"])
