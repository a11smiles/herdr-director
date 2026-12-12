"""Run the same-named project test body, preserving arguments, cwd and exit status.

The project owns the test body; this kit entry only routes to it. An absent,
non-file or unreadable target is named on stderr and refused with exit 2.
"""
import os
import runpy
import sys

HERE = os.path.realpath(__file__)
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE))))
MOVED = os.path.join(ROOT, ".process", "project", "tests", os.path.basename(HERE))

sys.dont_write_bytecode = True
if not os.path.isfile(MOVED):
    print("%s: the moved runner %s is not a file" % (os.path.basename(HERE), MOVED), file=sys.stderr)
    sys.exit(2)
if not os.access(MOVED, os.R_OK):
    print("%s: the moved runner %s can't be read" % (os.path.basename(HERE), MOVED), file=sys.stderr)
    sys.exit(2)
runpy.run_path(MOVED, run_name="__main__")
