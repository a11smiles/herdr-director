"""Wrapper (#1831): set_status.py moved to .process/scripts/; this path stays until the integration PR.

Imported as `set_status`, it loads the moved file and registers it in sys.modules under that name, so an importer gets
the moved module itself and a mock.patch.object of one of its names reaches the functions that use it. Run as a
script, it runs the moved module's main. The moved file is found in the nearest folder above this file's real path
that holds .process/scripts/set_status.py (the repository root, or the root of a copy of the scripts a test builds).
"""
import importlib.util
import os
import sys

sys.dont_write_bytecode = True


def moved_path():
    """The moved set_status.py in the nearest folder above this file's real path that holds one."""
    folder = os.path.dirname(os.path.realpath(__file__))
    while True:
        candidate = os.path.join(folder, ".process", "scripts", "set_status.py")
        if os.path.isfile(candidate):
            return candidate
        if os.path.dirname(folder) == folder:
            raise SystemExit("set_status.py: no .process/scripts/set_status.py in any folder above it")
        folder = os.path.dirname(folder)


spec = importlib.util.spec_from_file_location("set_status", moved_path())
moved = importlib.util.module_from_spec(spec)
sys.modules["set_status"] = moved
spec.loader.exec_module(moved)

if __name__ == "__main__":
    sys.exit(moved.main(sys.argv[1:]))
