"""Neutral entry for the project-owned runner; preserves arguments and exit status."""
import os
import runpy
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))
MOVED = os.path.join(ROOT, ".process", "project", "tests", os.path.basename(__file__))
if not os.path.isfile(MOVED):
    print("%s: project runner %s is not a file" % (os.path.basename(__file__), MOVED), file=sys.stderr)
    sys.exit(2)
if not os.access(MOVED, os.R_OK):
    print("%s: project runner %s can't be read" % (os.path.basename(__file__), MOVED), file=sys.stderr)
    sys.exit(2)
runpy.run_path(MOVED, run_name="__main__")
