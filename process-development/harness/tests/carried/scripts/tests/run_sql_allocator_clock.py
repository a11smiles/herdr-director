"""Independent admission-clock contracts using only temporary allocator files."""
import fcntl
import importlib.util
import os
from pathlib import Path
import tempfile
import threading
import unittest
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[3]


def load():
    spec = importlib.util.spec_from_file_location("clock_lease", ROOT / ".process/scripts/sql-lease.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AdmissionClockTests(unittest.TestCase):
    def test_partial_acquisition_closes_obtained_handle_before_retry_deadline(self):
        module = load()
        with tempfile.TemporaryDirectory() as temporary:
            paths = [Path(temporary) / name for name in ("first", "second")]
            for path in paths:
                path.mkdir()
            obtained = []
            real_try = module.try_pool

            def attempt_pool(*args, **kwargs):
                result = real_try(*args, **kwargs)
                if result[0] is not None:
                    obtained.append(result[0])
                return result

            first = os.open(str(paths[0]), os.O_RDONLY)
            try:
                second = os.open(str(paths[1]), os.O_RDONLY)
                try:
                    folders = [(first, str(paths[0])), (second, str(paths[1]))]
                    with (paths[1] / "p1").open("w+") as blocker, module.open_admission(
                            str(Path(temporary) / "admission")) as admission:
                        fcntl.flock(blocker, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        clock = mock.Mock()
                        clock.monotonic.return_value = 0
                        clock.sleep.side_effect = module.Refused("synthetic deadline")
                        with mock.patch.object(module, "holders_of", return_value=[]), mock.patch.object(
                                module, "try_pool", side_effect=attempt_pool):
                            with self.assertRaisesRegex(module.Refused, "synthetic deadline"):
                                module.acquire(folders, admission, (["p1"], ["p1", "reviewer"]),
                                               1, mock.Mock(), mock.Mock(), clock=clock)
                        self.assertEqual(1, len(obtained))
                        self.assertTrue(obtained[0].closed)
                        with (paths[0] / "p1").open("r+") as contender:
                            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        with module.open_admission(str(Path(temporary) / "admission")) as contender:
                            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(second)
            finally:
                os.close(first)

    def test_contended_admission_uses_injected_deadline_and_releases_partial_handles(self):
        module = load()
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            admission = module.open_admission(str(folder / "admission"))
            blocker = module.open_admission(str(folder / "admission"))
            fcntl.flock(blocker, fcntl.LOCK_EX | fcntl.LOCK_NB)
            partial = (folder / "partial").open("w+")
            fcntl.flock(partial, fcntl.LOCK_EX | fcntl.LOCK_NB)
            clock = mock.Mock()
            clock.monotonic.return_value = 0
            clock.sleep.side_effect = module.Refused("synthetic deadline")
            # A bounded independent release makes the uncorrected source return;
            # its failure is the missing deadline assertion, never a hung test.
            release = threading.Timer(0.15, lambda: fcntl.flock(blocker, fcntl.LOCK_UN))
            release.start()
            try:
                with mock.patch.object(module, "attempt", return_value=("p1", [partial], None, [])) as attempt:
                    try:
                        with self.assertRaisesRegex(module.Refused, "synthetic deadline"):
                            module.acquire([], admission, (["p1"], ["p1", "reviewer"]), 1,
                                           mock.Mock(), mock.Mock(), clock=clock)
                    finally:
                        module.release_all([partial], False)
                    attempt.assert_not_called()
                clock.sleep.assert_called_once_with(0.005)
                self.assertTrue(partial.closed)
                with (folder / "partial").open("r+") as contender:
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                release.join(1)
                partial.close()
                admission.close()
                blocker.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
