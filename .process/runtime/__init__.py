"""Keep a machine entry point on one complete release for its lifetime."""
from pathlib import Path


class _Snapshot:
    """The release this process runs, copied under the installed kit's state folder. The system's own cleanup of the
    temporary folder removes files nobody has read for three days, which gutted the code of a broker that ran
    longer; nothing but the kit removes a folder here."""

    def __init__(self, name, root=None):
        self.name = name
        self.root = root  # the installed kit this snapshot copies: what a program that outlives this process starts from

    def cleanup(self):
        import shutil
        shutil.rmtree(self.name, ignore_errors=True)


def _installed_snapshot():
    import atexit
    import fcntl
    import hashlib
    import os
    import runpy

    root = Path(__file__).resolve().parents[1]
    if root != (Path.home()/".process").resolve() or not (root/".update.lock").is_file():
        return None
    with (root/".update.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        try:
            release = hashlib.sha256((root/"release-manifest.json").read_bytes()).hexdigest()[:16]
        except OSError:
            release = "unsigned"
        folder = root/"state"/"snapshots"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # The name carries the release and the process that runs it, in the form the kit's cleanup reads its maker from.
        made = folder/f"{release}-p{os.getpid()}-{os.urandom(4).hex()}"
        made.mkdir(mode=0o700)
        snapshot = _Snapshot(str(made), root)
        try:
            export = runpy.run_path(str(root/"runtime/update.py"))["_export_worker_payload"]
            export(root, made/"kit", soft=True)
            (made/"installed-root").write_text(str(root))  # beside the kit: where a program started from inside it finds the installed kit
        except BaseException:
            snapshot.cleanup()
            raise
    atexit.register(snapshot.cleanup)
    return snapshot


_snapshot = _installed_snapshot()
if _snapshot is not None:
    import sys

    _kit = Path(_snapshot.name)/"kit"
    __path__ = [str(_kit/"runtime")]
    sys.path.insert(0, str(_kit))

def kit_root():
    """The kit a program started from here runs, which is the installed kit whenever this code runs from it or from any
    snapshot of it (a snapshot is removed when its process exits, so a program that outlives or follows that process must
    start from the installed kit and take its own snapshot); else the folder this package is in."""
    if _snapshot is not None and _snapshot.root:
        return Path(_snapshot.root)
    here = Path(__file__).resolve().parents[1]
    # Inside a snapshot (<installed>/state/snapshots/<name>/kit) the folder beside the kit names the installed kit,
    # accepted only when it is where the snapshot lies and is a kit.
    if here.name == "kit" and here.parents[1].name == "snapshots":
        try:
            named = Path((here.parent/"installed-root").read_text().strip()).resolve()
        except (OSError, ValueError):
            return here
        if (named/"state"/"snapshots" == here.parents[1] and (named/"release-manifest.json").is_file()
                and (named/"runtime/__init__.py").is_file()):
            return named
    return here


try:
    # Every temporary folder this process makes from here on is named and recorded as ours, so that a sweep can
    # remove it if the process is killed before it removes the folder itself.
    from .temp_cleanup import claim as _claim, mark_new_folders as _mark_new_folders
    _mark_new_folders()
    if _snapshot is not None:
        _claim(_snapshot.name)  # beside the snapshot's kit folder, never in it
except Exception:  # cleanup bookkeeping never stops a kit program from starting
    pass
