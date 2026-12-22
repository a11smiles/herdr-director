import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import kit.runtime as runtime_package

SOURCE = Path(runtime_package.__file__)
KIT = SOURCE.resolve().parents[1]
PUBLIC = ("adapters", "bin", "definitions", "guide", "policy", "roles", "runtime", "scripts", "skills", "templates",
          "workflows", "pr-metadata-rubric.md", "security-review.md", "config.json")

# What a stub job adds to the installed kit: no broker configuration, no tracker; its collection outlasts the caller's
# wait, then imports a runtime module nothing has imported yet and records a row where the test looks.
STUB = '''

class BrokerRuntime:
    class _Store:
        def read(self):
            return None, {}

    def __init__(self, args):
        self.cfg = dict(cache=os.environ["STUB_CACHE"])
        self.store = self._Store()


def _collect_inline(rt, args, now, on_fault=None, resume=False):
    import time as _time
    _time.sleep(float(os.environ["STUB_COLLECT_SECONDS"]))
    from . import ancestor_blockers as exemptions
    Path(rt.cfg["cache"], "row.json").write_text(json.dumps(dict(job=args.job, module=exemptions.__name__, pid=os.getpid(),
                                                                  loaded_from=exemptions.__file__)))
    return [dict(job=args.job)]
'''


def install(home, stub=False):
    installed = home / ".process"
    installed.mkdir(parents=True)
    for name in PUBLIC:
        if (KIT / name).is_dir():
            shutil.copytree(KIT / name, installed / name, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
        elif (KIT / name).is_file():
            shutil.copy2(KIT / name, installed / name)
    if stub:
        with (installed / "runtime/broker_cli.py").open("a") as source:
            source.write(STUB)
        text = (installed / "runtime/job_detach.py").read_text()
        assert "WAIT = 20 " in text
        (installed / "runtime/job_detach.py").write_text(text.replace("WAIT = 20 ", "WAIT = 1 ", 1))
    files = {}
    for path in sorted(installed.rglob("*")):
        if path.is_file():
            files[path.relative_to(installed).as_posix()] = dict(
                mode=path.stat().st_mode & 0o777, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    (installed / "release-manifest.json").write_text(json.dumps(dict(format=1, files=files)))
    (installed / ".update.lock").write_bytes(b"")
    return installed


class TheWorkerOfAScheduledCheckOutlivesTheCallersSnapshot(unittest.TestCase):
    def test_a_check_started_by_process_job_tick_finishes_after_job_tick_and_its_snapshot_are_gone(self):
        with tempfile.TemporaryDirectory() as scratch:
            scratch = Path(scratch).resolve()
            home = scratch / "home"
            installed = install(home, stub=True)
            project = scratch / "project"
            (project / ".process").mkdir(parents=True)
            (project / ".process/project.json").write_text(json.dumps(dict(repository=dict(slug="o/r", defaultBranch="main"))))
            for command in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
                subprocess.run(["git", "-C", str(project), *command], check=True, capture_output=True)
            cache = scratch / "cache"
            cache.mkdir()
            (home / ".process/brokers").mkdir()
            (home / ".process/brokers" / (hashlib.sha256(b"o/r").hexdigest() + ".json")).write_text("{}")
            log = scratch / "tick.log"
            env = dict(PATH=os.environ["PATH"], HOME=str(home), TMPDIR=str(scratch), PYTHONDONTWRITEBYTECODE="1",
                       STUB_CACHE=str(cache), STUB_COLLECT_SECONDS="4")
            with log.open("w") as stderr:
                done = subprocess.run([sys.executable, "-B", str(installed / "bin/process"), "job-tick", "--project", str(project),
                                       "--job", "train-build", "--since-ms", str(int((time.time() - 300) * 1000))],
                                      stdout=subprocess.PIPE, stderr=stderr, text=True, timeout=120, cwd=scratch, env=env)
            self.assertEqual(done.returncode, 0, log.read_text()[-2000:])
            snapshots = installed / "state/snapshots"
            self.assertFalse((cache / "row.json").exists())  # the worker is still collecting
            for _ in range(100):
                if (cache / "row.json").exists():
                    break
                time.sleep(0.2)
            self.assertTrue((cache / "row.json").exists(), "the worker died with the caller's snapshot: " + log.read_text()[-1500:]
                            + "".join(path.read_text()[-1500:] for path in cache.glob("job-worker-*.log")))
            row = json.loads((cache / "row.json").read_text())
            self.assertEqual(row["module"], "runtime.ancestor_blockers")
            # the worker runs on a snapshot of its own, never on the one job-tick made and removed
            self.assertIn(f"-p{row['pid']}-", row["loaded_from"])
            for _ in range(50):
                if not list(snapshots.iterdir()):
                    break
                time.sleep(0.2)
            self.assertEqual(list(snapshots.iterdir()), [])


class KitRootIsTheInstalledKitWhereverTheCodeRunsFrom(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.installed = self.home / ".process"
        (self.installed / "runtime").mkdir(parents=True)
        (self.installed / "runtime/__init__.py").write_text("")
        (self.installed / "release-manifest.json").write_text("{}")
        (self.installed / ".update.lock").write_bytes(b"")
        saved = list(sys.path)
        self.addCleanup(lambda: setattr(sys, "path", saved))

    def snapshot_kit(self, parent, name="r-p1-aa", record=True):
        made = parent / name
        (made / "kit/runtime").mkdir(parents=True)
        if record:
            (made / "installed-root").write_text(str(self.installed))
        return made / "kit"

    def kit_root_of(self, kit):
        namespace = {"__file__": str(kit / "runtime/__init__.py"), "__name__": "somewhere_runtime"}
        with patch.dict(os.environ, {"HOME": str(self.home)}):
            exec(compile(SOURCE.read_text(), str(SOURCE), "exec"), namespace)
        return namespace["kit_root"]()

    def test_a_process_on_the_installed_kit_without_a_lock_to_snapshot_is_its_own_root(self):
        (self.installed / ".update.lock").unlink()
        self.assertEqual(self.kit_root_of(self.installed), self.installed)

    def test_a_process_running_inside_a_snapshot_of_the_installed_kit_resolves_the_installed_kit(self):
        kit = self.snapshot_kit(self.installed / "state/snapshots")
        self.assertEqual(self.kit_root_of(kit), self.installed)

    def test_a_snapshot_whose_record_names_another_folder_is_not_trusted(self):
        kit = self.snapshot_kit(self.installed / "state/snapshots")
        (kit.parent / "installed-root").write_text(str(self.home))
        self.assertEqual(self.kit_root_of(kit), kit)

    def test_a_source_checkout_is_its_own_root(self):
        kit = self.home / "checkout/.process"
        (kit / "runtime").mkdir(parents=True)
        self.assertEqual(self.kit_root_of(kit), kit)
