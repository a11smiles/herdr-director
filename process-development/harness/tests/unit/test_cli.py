import json
import os
from datetime import date
from pathlib import Path
import subprocess
import tempfile
import unittest

PROGRAM = Path(__file__).resolve().parents[2] / "kit/bin/process"


class CliTests(unittest.TestCase):
    def test_candidates_reads_configured_project_without_claiming_a_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", root], check=True)
            cfg = root / ".process"
            cfg.mkdir()
            tracker = dict(kind="github-project", number=2, owner="owner",
                           statusField="Workflow", iterationField="Sprint")
            (cfg / "project.json").write_text(json.dumps(dict(
                repository=dict(slug="owner/project", defaultBranch="main"), tracker=tracker)))
            iteration = dict(id="current", startDate=date.today().isoformat(), duration=1)
            issue = dict(__typename="Issue", number=13, state="OPEN", createdAt="2026-01-01",
                         repository=dict(nameWithOwner="owner/project"), issueType=dict(name="Task"))
            row = dict(id="item", isArchived=False, content=issue, status=dict(name="Planned"),
                       iteration=dict(iterationId="current"))
            node = dict(iterationField=dict(configuration=dict(iterations=[iteration], completedIterations=[])),
                        items=dict(totalCount=1, nodes=[row], pageInfo=dict(hasNextPage=False)))
            (root / "page.json").write_text(json.dumps(dict(data=dict(node=node))))
            gh = root / "gh"
            gh.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["project", "view", "2", "--owner", "owner", "--format", "json"]:
    print(json.dumps({"id":"project"}))
elif args[:2] == ["api", "graphql"] and {"field=Workflow","iteration=Sprint","project=project"} <= set(args) and "mutation" not in args[3]:
    print(Path(__file__).with_name("page.json").read_text())
else:
    sys.exit(1)
""")
            gh.chmod(0o755)
            result = subprocess.run([PROGRAM, "candidates", "--project", root],
                                    env=dict(os.environ, PATH=str(root)+os.pathsep+os.environ["PATH"]),
                                    check=True, capture_output=True, text=True)
            self.assertEqual(json.loads(result.stdout), dict(project="project", iteration="current",
                             scanned=1, issues=[dict(issue=13, status="Planned", parent=None)]))

    def test_real_entry_accepts_spaced_paths_without_evaluation(self):
        with tempfile.TemporaryDirectory(prefix="example project ") as x:
            root = Path(x).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            cfg = root / ".process"
            cfg.mkdir()
            (cfg / "project.json").write_text(
                '{"repository":{"slug":"owner/project","defaultBranch":"main"}}'
            )

            def run(*args):
                return subprocess.run([PROGRAM, *args], capture_output=True, text=True)

            result = run("inspect", "--project", str(cfg))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["root"], str(root))
            self.assertEqual(run("invalid").returncode, 2)
            self.assertEqual(
                run("inspect", "--project", str(root / "absent")).returncode, 3
            )
            remote = root / "remote"
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
            status = run(
                "status",
                "--project",
                str(root),
                "--remote",
                str(remote),
                "--cache",
                str(root / "scratch"),
            )
            self.assertEqual(status.returncode, 0, status.stderr)
            self.assertEqual(json.loads(status.stdout)["open_count"], 0)
