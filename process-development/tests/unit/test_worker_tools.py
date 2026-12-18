"""The broker rebuilds and registers a worker image built for other tools, and a worker's limits follow its image."""
import json
import os
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime import worker, worker_tools
from kit.runtime.dispatch import Refused
from kit.runtime.guard_sessions import worker_images

OLD, NEW = "sha256:"+"a"*64, "sha256:"+"b"*64


class Registered(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root/"state").mkdir()
        self.path = root/"broker.json"
        self.cfg = dict(project="o/r", workerImage=OLD, worktree=str(root), cache=str(root/"state"/"cache"), other="kept")
        self.path.write_text(json.dumps(self.cfg))
        os.chmod(self.path, 0o600)

    def saved(self):
        return json.loads(self.path.read_text())


class RefreshTests(Registered):
    def test_a_stale_image_is_rebuilt_from_the_registered_one_and_registered_after_its_preflight(self):
        said = []
        current = SimpleNamespace(check=Mock(return_value=(True, "holds the tools")), build=Mock())
        self.assertIsNone(worker_tools.refresh(self.path, self.cfg, tools=current, out=said.append))
        current.build.assert_not_called()
        self.assertEqual((said, self.saved()["workerImage"]), ([], OLD))
        stale = SimpleNamespace(check=Mock(return_value=(False, "built for other tools: build it again")),
                                build=Mock(return_value=NEW))
        self.assertEqual(worker_tools.refresh(self.path, self.cfg, tools=stale, out=said.append), NEW)
        self.assertEqual(stale.build.call_args.args, (self.cfg["worktree"], OLD))
        saved = self.saved()
        self.assertEqual((saved["workerImage"], saved["retiredWorkerImages"], saved["other"]), (NEW, [OLD], "kept"))
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertIn("workers already running keep "+OLD, said[-1])
        self.assertEqual(worker_images(saved), {OLD, NEW})  # a worker started before the rebuild is still this project's
        # a failed preflight raises out of the build: nothing is registered
        failing = SimpleNamespace(check=stale.check, build=Mock(side_effect=RuntimeError("failed its preflight")))
        with self.assertRaisesRegex(RuntimeError, "preflight"):
            worker_tools.refresh(self.path, dict(self.cfg, workerImage=NEW), tools=failing, out=said.append)
        self.assertEqual(self.saved()["workerImage"], NEW)
        # a registration that moved while the image was built is left as it is
        with self.assertRaisesRegex(Refused, "registration changed"):
            worker_tools.refresh(self.path, self.cfg, tools=stale, out=said.append)
        self.assertEqual(self.saved()["workerImage"], NEW)


class WatchTests(Registered):
    def test_the_broker_checks_at_start_and_restarts_only_on_an_adopted_image(self):
        now = [0]
        results = []
        class Pool:
            def submit(self, fn, *args):
                future = Future()
                outcome = results.pop(0)
                future.set_exception(outcome) if isinstance(outcome, Exception) else future.set_result(outcome)
                return future
            def shutdown(self, wait=True):
                pass
        watch = worker_tools.WorkerImageWatch(self.cfg, self.path, reload_exit=75, clock=lambda: now[0], pool=Pool())
        results[:] = [None, RuntimeError("the worker image failed its preflight"), NEW]
        watch.poll()            # the first poll checks at once
        watch.poll()            # current image: nothing more until the interval passes
        self.assertEqual(len(results), 2)
        now[0] = 600
        watch.poll()
        watch.poll()            # a failed rebuild is said and the registered image stays in use
        self.assertEqual((len(results), watch.said), (1, "Worker image not rebuilt: the worker image failed its preflight"))
        now[0] = 1200
        watch.poll()
        with self.assertRaises(SystemExit) as stop:
            watch.poll()
        self.assertEqual(stop.exception.code, 75)
        watch.close()


class WorkerLimitTests(unittest.TestCase):
    def test_a_workers_limits_follow_its_image_within_the_ceiling(self):
        flags = worker.resource_flags
        self.assertEqual(flags(OLD, limits=lambda image: {}), ["--pids-limit=256", "--memory=1g"])
        self.assertEqual(flags(OLD, limits=lambda image: dict(pids=2560, memoryMb=8192)), ["--pids-limit=2560", "--memory=8192m"])
        self.assertEqual(flags(OLD, matrix=True, limits=lambda image: dict(pids=99999, memoryMb=99999)),
                         [f"--pids-limit={worker.PIDS_CEILING}", f"--memory={worker.MEMORY_CEILING_MB}m"])
        # a declaration never lowers a worker below the usual
        self.assertEqual(flags(OLD, matrix=True, limits=lambda image: dict(pids=10, memoryMb=10)), ["--pids-limit=256", "--memory=3g"])
        self.assertEqual(flags(OLD, browser=True, limits=lambda image: {}), ["--pids-limit=256", "--memory=2g"])
        # the labels are read once per image; an image without them, or docker unreachable, asks for nothing
        seen = []
        def docker(argv, **options):
            seen.append(argv[-1])
            return SimpleNamespace(returncode=0, stdout="2560 8192\n")
        worker._LIMITS.pop(NEW, None)
        self.assertEqual(worker.image_limits(NEW, docker), dict(pids=2560, memoryMb=8192))
        self.assertEqual(worker.image_limits(NEW, docker), dict(pids=2560, memoryMb=8192))
        self.assertEqual(seen, [NEW])
        worker._LIMITS.pop(NEW, None)
        self.assertEqual(worker.image_limits(NEW, Mock(return_value=SimpleNamespace(returncode=0, stdout="<no value> <no value>\n"))), {})
        worker._LIMITS.pop(NEW, None)
        self.assertEqual(worker.image_limits(NEW, Mock(side_effect=OSError("no docker"))), {})
        worker._LIMITS.pop(NEW, None)


if __name__ == "__main__":
    unittest.main()
