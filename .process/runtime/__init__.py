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

try:
    # Every temporary folder this process makes from here on is named and recorded as ours, so that a sweep can
    # remove it if the process is killed before it removes the folder itself.
    from .temp_cleanup import claim as _claim, mark_new_folders as _mark_new_folders
    _mark_new_folders()
    if _snapshot is not None:
        _claim(_snapshot.name)  # beside the snapshot's kit folder, never in it
except Exception:  # cleanup bookkeeping never stops a kit program from starting
    pass
