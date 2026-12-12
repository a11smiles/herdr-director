"""Keep a machine entry point on one complete release for its lifetime."""
from pathlib import Path


def _installed_snapshot():
    import fcntl
    import runpy
    import tempfile

    root = Path(__file__).resolve().parents[1]
    if root != (Path.home()/".process").resolve() or not (root/".update.lock").is_file():
        return None
    with (root/".update.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        temporary = tempfile.TemporaryDirectory(prefix="herdr-runtime-")
        try:
            export = runpy.run_path(str(root/"runtime/update.py"))["_export_worker_payload"]
            export(root, Path(temporary.name)/"kit")
        except BaseException:
            temporary.cleanup()
            raise
    return temporary


_snapshot = _installed_snapshot()
if _snapshot is not None:
    import sys

    _kit = Path(_snapshot.name)/"kit"
    __path__ = [str(_kit/"runtime")]
    sys.path.insert(0, str(_kit))
