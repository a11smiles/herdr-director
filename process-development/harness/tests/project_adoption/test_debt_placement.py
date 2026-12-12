"""Check debt placement through the adopted issue writer and board-field readback."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_matrix_tools import BASELINE, DEVELOPMENT


class DebtPlacementTests(unittest.TestCase):
    def test_native_fields_for_debt_capacity_security_precedence_and_backlog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "native.tar"
            subprocess.run(["git", "-C", os.environ["PROCESS_VETTING_MULTIPLI_CLONE"], "archive",
                            "--output=" + str(archive), BASELINE, ".claude/scripts", ".claude/hooks/lib",
                            ".process"], check=True)
            subprocess.run(["tar", "-xf", archive, "-C", root], check=True)
            scripts = root / ".claude/scripts"
            shutil.copy2(DEVELOPMENT / "integration/multipli/.claude/scripts/new_issue.py", scripts)
            with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
                fixture = runpy.run_path(str(scripts / "tests/run_new_issue.py"))
            fake = fixture["fake"]

            def prepare(home):
                cli = Path(home)/".process/bin/process"
                cli.parent.mkdir(parents=True)
                shutil.copyfile(DEVELOPMENT/"integration/multipli/.claude/scripts/tests/fake-gh/process-fixture.txt", cli)
                cli.chmod(0o700)

            def create(kind, state, labels):
                body = root / "body.md"
                body.write_text(fixture["body_for"](kind))
                args = [fixture["TITLE"], str(body), "Todo", "--kind", kind, "--milestone", "MVP",
                        "--parent", "500"]
                for label in labels:
                    args.extend(["--label", label])
                if kind == "Requirement":
                    args.extend(["--tasks", "1"])
                with patch.dict(os.environ, PROCESS_DEBT_FINDING="b" * 64):
                    result = fake.run(args, state, command=str(scripts / "new-issue.sh"), prepare=prepare)
                self.assertEqual(result.code, 0, result.err)
                self.assertIn("#901 Body: matches the body file", result.out)
                item = next(i for i in result.final["items"] if i["content"].get("number") == 901)
                self.assertEqual(item["status"], "Todo")
                return item.get("iteration")

            for labels, full, expected in [
                    (["debt"], [], "MVP4"), (["debt", "stream:security"], [], "MVP2"),
                    (["debt"], ["MVP4"], "MVP5"), (["debt"], ["MVP4", "MVP5", "MVP6"], None)]:
                with self.subTest(labels=labels, full=full):
                    state = fixture["world"]((500, "Feature", None, "MVP1"), repo_labels=labels)
                    for index, iteration in enumerate(full):
                        state["items"].extend(fixture["tasks"](iteration, 150, start=2000 + 200 * index))
                    placed = create("Requirement", state, labels)
                    self.assertEqual(placed, expected)
                    child_state = fixture["world"]((500, "Requirement", None, placed), repo_labels=labels)
                    self.assertEqual(create("Task", child_state, labels), expected)
