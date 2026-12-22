import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import kit.runtime as runtime_package

KIT = Path(runtime_package.__file__).resolve().parents[1]
PUBLIC = ("adapters", "bin", "definitions", "guide", "policy", "roles", "runtime", "scripts", "skills", "templates",
          "workflows", "pr-metadata-rubric.md", "security-review.md", "config.json")

DRIVER = """
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path.home() / '.process'))
import runtime
from runtime import broker_cli, job_detach
seen = []
job_detach.answer = lambda rt, args, argv, **options: seen.append(list(argv)) or []
broker_cli._inventory_due(SimpleNamespace(cfg={}), SimpleNamespace(worker=None, worker_at=None, slot=None, job='train-build',
                                                                    now=True, since_ms=None, config='c'))
print(runtime._snapshot.name)
print(' '.join(str(part) for part in seen[0]))
"""


class DetachedWorkerRunsFromTheInstalledKit(unittest.TestCase):
    def test_the_worker_of_a_check_is_started_from_the_installed_kit_never_from_the_callers_private_snapshot(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch).resolve() / "home"
            installed = home / ".process"
            installed.mkdir(parents=True)
            files = {}
            for name in PUBLIC:
                if (KIT / name).is_dir():
                    shutil.copytree(KIT / name, installed / name, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
                elif (KIT / name).is_file():
                    shutil.copy2(KIT / name, installed / name)
            for path in sorted(installed.rglob("*")):
                if path.is_file():
                    files[path.relative_to(installed).as_posix()] = dict(
                        mode=path.stat().st_mode & 0o777, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            (installed / "release-manifest.json").write_text(json.dumps(dict(format=1, files=files)))
            (installed / ".update.lock").write_bytes(b"")
            done = subprocess.run([sys.executable, "-B", "-c", DRIVER], capture_output=True, text=True, timeout=300, cwd=scratch,
                                  env=dict(PATH=os.environ["PATH"], HOME=str(home), TMPDIR=scratch, PYTHONDONTWRITEBYTECODE="1"))
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            snapshot, argv = done.stdout.splitlines()
            self.assertIn(str(installed / "bin/process-broker"), argv)
            self.assertNotIn(snapshot, argv)
